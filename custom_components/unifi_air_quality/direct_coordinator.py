"""Direct mode in Home Assistant: the shared listener and a push coordinator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from homeassistant.components import network
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .api import AirQualitySensor, CannotConnect, InvalidAuth, Reading
from .const import (
    CONF_ADOPTED,
    CONF_CONSOLE_HOST,
    CONF_FIRMWARE_VERSION,
    CONF_FOLLOW_SOURCE_IP,
    CONF_RING_LED_BRIGHTNESS,
    CONF_TOKEN,
    CONNECTION_CHECK_INTERVAL,
    DOMAIN,
    LOGGER,
    NOT_CONNECTED_GRACE_PERIOD,
)
from .coordinator import UnifiAirQualityConfigEntry
from .direct.client import CONSOLE_PORT, SensorClient, normalize_mac
from .direct.protocol import SET_CONFIG
from .direct.server import ConsoleServer, SensorConnection, SensorNotConnected
from .direct.tls import create_server_ssl_context, ensure_certificate

# Where the listener binds: all interfaces, on the port given to the sensor.
# Tests patch these to 127.0.0.1 and 0.
LISTEN_HOST: str | None = None
LISTEN_PORT = CONSOLE_PORT
# After the sensor connects, wait this long before sending it its settings:
# it asks for the time first. Tests patch this to 0.
SETTINGS_DELAY = 5.0


@dataclass
class _SharedServer:
    server: ConsoleServer
    users: int = 0


DATA_SERVER: HassKey[_SharedServer] = HassKey(f"{DOMAIN}_direct_server")
DATA_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_direct_lock")


async def async_acquire_server(hass: HomeAssistant) -> ConsoleServer:
    """Return the shared listener, starting it for the first direct entry."""
    async with hass.data.setdefault(DATA_LOCK, asyncio.Lock()):
        if (shared := hass.data.get(DATA_SERVER)) is None:
            cert_dir = Path(hass.config.path(STORAGE_DIR, DOMAIN))

            def _create_ssl_context():
                return create_server_ssl_context(*ensure_certificate(cert_dir))

            ssl_context = await hass.async_add_executor_job(_create_ssl_context)
            server = ConsoleServer(ssl_context, host=LISTEN_HOST, port=LISTEN_PORT)
            try:
                await server.start()
            except OSError as err:
                await server.stop()
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="listener_failed",
                    translation_placeholders={
                        "port": str(LISTEN_PORT),
                        "error": str(err),
                    },
                ) from err
            shared = hass.data[DATA_SERVER] = _SharedServer(server)
        shared.users += 1
        return shared.server


async def async_release_server(hass: HomeAssistant) -> None:
    """Stop the shared listener when the last direct entry is unloaded."""
    async with hass.data.setdefault(DATA_LOCK, asyncio.Lock()):
        if (shared := hass.data.get(DATA_SERVER)) is None:
            return
        shared.users -= 1
        if shared.users <= 0:
            del hass.data[DATA_SERVER]
            await shared.server.stop()


def create_sensor_client(hass: HomeAssistant, data: dict[str, object]) -> SensorClient:
    """Create a client for the sensor's HTTPS API."""
    return SensorClient(
        async_get_clientsession(hass, verify_ssl=False),
        str(data[CONF_HOST]),
        str(data[CONF_USERNAME]),
        str(data[CONF_PASSWORD]),
    )


class DirectCoordinator(DataUpdateCoordinator[dict[str, AirQualitySensor]]):
    """Hold one sensor's pushed readings; it is the sensor's SensorListener.

    Entities are unavailable while the sensor is disconnected and, after it
    (re)connects, until the first reading: a freshly booted sensor needs
    about 50 seconds.
    """

    config_entry: UnifiAirQualityConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: UnifiAirQualityConfigEntry,
        server: ConsoleServer,
        client: SensorClient,
    ) -> None:
        """Initialize the coordinator."""
        self.mac = normalize_mac(str(config_entry.data[CONF_MAC]))
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{self.mac}",
            update_interval=None,
        )
        self._server = server
        self._client = client
        self._auth_warned = False
        self._settings_task: asyncio.Task[None] | None = None
        self._sensor = AirQualitySensor(
            id=self.mac,
            mac=self.mac,
            name=config_entry.title,
            nvr_mac=None,
            firmware_version=config_entry.data.get(CONF_FIRMWARE_VERSION),
            is_connected=False,
        )
        self.data = {self.mac: self._sensor}

    async def _async_update_data(self) -> dict[str, AirQualitySensor]:
        # Data is pushed; a manual refresh just returns the current state.
        return {self.mac: self._sensor}

    @property
    def ring_led_brightness(self) -> int | None:
        """Return the ring LED brightness last set from Home Assistant.

        The sensor doesn't report its settings, so this is None until one is
        set here.
        """
        value = self.config_entry.data.get(CONF_RING_LED_BRIGHTNESS)
        return value if isinstance(value, int) else None

    async def async_set_ring_led_brightness(self, value: int) -> None:
        """Set the ring LED brightness (0-100) and keep it for reconnects."""
        await self._async_set_config({"ringLedBrightness": value})
        self._update_entry(**{CONF_RING_LED_BRIGHTNESS: value})
        self.async_update_listeners()

    async def _async_set_config(self, config: dict[str, object]) -> None:
        try:
            response = await self._server.send_request(self.mac, SET_CONFIG, config)
        except SensorNotConnected as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="sensor_not_connected"
            ) from err
        except TimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="sensor_no_response"
            ) from err
        if response.error_code is not None:
            # Seen with error code -61 on firmware 1.0.19 although the
            # setting was applied, so it isn't treated as a failure.
            LOGGER.debug(
                "Sensor %s answered %s %s with error %s %r",
                self.mac,
                SET_CONFIG,
                config,
                response.error_code,
                response.head.get("error"),
            )

    async def _async_apply_settings(self) -> None:
        """Send the settings kept in Home Assistant to a sensor that connected."""
        await asyncio.sleep(SETTINGS_DELAY)
        if (brightness := self.ring_led_brightness) is None:
            return
        try:
            await self._async_set_config({"ringLedBrightness": brightness})
        except HomeAssistantError as err:
            LOGGER.debug("Could not send settings to sensor %s: %s", self.mac, err)

    def _cancel_settings_task(self) -> None:
        if self._settings_task is not None:
            self._settings_task.cancel()
            self._settings_task = None

    async def async_readopt(self) -> str | None:
        """Adopt the sensor again, to Home Assistant's current address.

        Return None on success, else the translation key of the error.
        """
        await self._async_console_host_changed()
        return await self.async_adopt()

    @property
    def issue_id(self) -> str:
        """Return the id of this sensor's "not connected" repair issue."""
        return f"not_connected_{self.config_entry.entry_id}"

    @callback
    def async_start(self) -> None:
        """Listen for the sensor and watch its connection.

        A new entry is adopted right away. After that, Home Assistant only
        re-adopts on its own when its IP address changed. A sensor that just
        disappears may have been reset to move it to another console, so it
        gets a repair issue with a re-adopt button instead.
        """
        entry = self.config_entry
        self._disconnected_since = dt_util.utcnow()
        entry.async_on_unload(self._server.register(self.mac, self))
        entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_check_connection, CONNECTION_CHECK_INTERVAL
            )
        )
        entry.async_on_unload(
            async_call_later(
                self.hass, NOT_CONNECTED_GRACE_PERIOD, self._async_check_connection
            )
        )
        entry.async_on_unload(
            lambda: ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        )
        entry.async_on_unload(self._cancel_settings_task)
        if not entry.data.get(CONF_ADOPTED):
            entry.async_create_background_task(
                self.hass, self.async_adopt(), f"{DOMAIN} adopt {self.mac}"
            )

    async def _async_check_connection(self, now: datetime) -> None:
        if self._server.is_connected(self.mac):
            return
        if (
            await self._async_console_host_changed()
            and await self.async_adopt() is None
        ):
            return
        if now - self._disconnected_since >= NOT_CONNECTED_GRACE_PERIOD:
            self._create_issue()

    async def _async_console_host_changed(self) -> bool:
        """Store and report a new Home Assistant address towards the sensor."""
        data = self.config_entry.data
        if not data.get(CONF_FOLLOW_SOURCE_IP, True):
            return False
        try:
            source_ip = await network.async_get_source_ip(
                self.hass, target_ip=str(data[CONF_HOST])
            )
        except Exception:  # noqa: BLE001 - keep the configured address
            return False
        if not source_ip or source_ip == data[CONF_CONSOLE_HOST]:
            return False
        LOGGER.info(
            "Home Assistant's address towards sensor %s changed from %s to %s",
            self.mac,
            data[CONF_CONSOLE_HOST],
            source_ip,
        )
        self._update_entry(**{CONF_CONSOLE_HOST: source_ip})
        return True

    async def async_adopt(self) -> str | None:
        """Point the sensor at this Home Assistant.

        Return None on success, else the translation key of the error.
        """
        data = self.config_entry.data
        try:
            info = await self._client.get_info()
            if info.mac != self.mac:
                LOGGER.warning(
                    "Device at %s is %s, not sensor %s; not adopting it",
                    data[CONF_HOST],
                    info.mac,
                    self.mac,
                )
                return "wrong_device"
            await self._client.adopt(
                str(data[CONF_CONSOLE_HOST]), str(data[CONF_TOKEN])
            )
        except InvalidAuth:
            if not self._auth_warned:
                # Typically adopted by a Protect console, which changes the
                # login. Don't take it back.
                LOGGER.warning(
                    "Sensor %s at %s rejected the login, so it can't be "
                    "adopted. Factory-reset it to use it with Home Assistant",
                    self.mac,
                    data[CONF_HOST],
                )
                self._auth_warned = True
            return "sensor_invalid_auth"
        except CannotConnect as err:
            LOGGER.debug("Could not adopt sensor %s: %s", self.mac, err)
            return "sensor_cannot_connect"
        self._auth_warned = False
        LOGGER.debug("Adopted sensor %s to %s", self.mac, data[CONF_CONSOLE_HOST])
        if info.firmware_version != self._sensor.firmware_version:
            self._update_entry(**{CONF_FIRMWARE_VERSION: info.firmware_version})
            self._publish(firmware_version=info.firmware_version)
        return None

    def _create_issue(self) -> None:
        data = self.config_entry.data
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="sensor_not_connected",
            translation_placeholders={
                "name": self.config_entry.title,
                CONF_HOST: str(data[CONF_HOST]),
            },
            data={"entry_id": self.config_entry.entry_id},
        )

    # SensorListener

    @callback
    def on_connected(self, connection: SensorConnection) -> None:
        """Handle the sensor connecting; readings follow."""
        data = self.config_entry.data
        changes: dict[str, object] = {}
        if not data.get(CONF_ADOPTED):
            changes[CONF_ADOPTED] = True
        if connection.ip and connection.ip != data[CONF_HOST]:
            changes[CONF_HOST] = connection.ip
        if changes:
            self._update_entry(**changes)
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        self._publish(is_connected=True, readings={})
        # The sensor may have rebooted or been reset, and Home Assistant
        # can't read its settings: send the ones kept here.
        self._cancel_settings_task()
        if self.ring_led_brightness is not None:
            self._settings_task = self.config_entry.async_create_background_task(
                self.hass, self._async_apply_settings(), f"{DOMAIN} settings {self.mac}"
            )

    @callback
    def on_reading(self, values: dict[str, float], timestamp: int | None) -> None:
        """Handle a reading."""
        self._publish(
            is_connected=True,
            readings={key: Reading(value=v, status=None) for key, v in values.items()},
        )

    @callback
    def on_disconnected(self) -> None:
        """Handle the connection closing."""
        self._disconnected_since = dt_util.utcnow()
        self._cancel_settings_task()
        self._publish(is_connected=False, readings={})

    def _publish(self, **changes: object) -> None:
        self._sensor = replace(self._sensor, **changes)  # type: ignore[arg-type]
        self.async_set_updated_data({self.mac: self._sensor})

    def _update_entry(self, **changes: object) -> None:
        entry = self.config_entry
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, **changes}
        )
