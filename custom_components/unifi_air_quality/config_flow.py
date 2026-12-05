"""Config flow for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import uuid

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.helpers.device_registry import format_mac
import voluptuous as vol

from . import create_client, is_direct
from .api import AirQualitySensor, CannotConnect, InvalidAuth
from .const import (
    AIR_QUALITY_MODEL,
    CONF_ADOPTED,
    CONF_CONNECTION_TYPE,
    CONF_CONSOLE_HOST,
    CONF_FIRMWARE_VERSION,
    CONF_FOLLOW_SOURCE_IP,
    CONF_TOKEN,
    CONNECTION_DIRECT,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    LOGGER,
)
from .direct.client import DEFAULT_PASSWORD, DEFAULT_USERNAME, SensorInfo

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)
DIRECT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_USERNAME, default=DEFAULT_USERNAME): str,
        vol.Required(CONF_PASSWORD, default=DEFAULT_PASSWORD): str,
    }
)
DIRECT_CONFIRM_SCHEMA = vol.Schema({vol.Required(CONF_CONSOLE_HOST): str})
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class UnifiAirQualityConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for UniFi Protect Air Quality."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._direct_data: dict[str, Any] = {}
        self._direct_info: SensorInfo | None = None
        self._suggested_console_host: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how the sensors are reached."""
        return self.async_show_menu(step_id="user", menu_options=["console", "direct"])

    async def async_step_console(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the sensors from a UniFi OS console running Protect."""
        errors: dict[str, str] = {}
        if user_input is not None:
            sensors, error = await self._async_fetch(user_input)
            if error:
                errors["base"] = error
            elif not sensors:
                return self.async_abort(reason="no_devices_found")
            else:
                await self.async_set_unique_id(_unique_id(user_input, sensors))
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                return self.async_create_entry(
                    title=user_input[CONF_HOST], data=user_input
                )

        return self.async_show_form(
            step_id="console",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_direct(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Find a sensor that Home Assistant will adopt itself."""
        errors: dict[str, str] = {}
        if user_input is not None:
            from .direct_coordinator import create_sensor_client

            try:
                info = await create_sensor_client(self.hass, user_input).get_info()
            except InvalidAuth:
                errors["base"] = "sensor_invalid_auth"
            except CannotConnect:
                errors["base"] = "sensor_cannot_connect"
            except Exception:
                LOGGER.exception("Unexpected error")
                errors["base"] = "unknown"
            else:
                if info.model != AIR_QUALITY_MODEL:
                    return self.async_abort(
                        reason="not_supported",
                        description_placeholders={"model": info.model or "?"},
                    )
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                if self._connected_via_console(info.mac):
                    return self.async_abort(reason="managed_by_console")
                self._direct_data = user_input
                self._direct_info = info
                return await self.async_step_direct_confirm()

        return self.async_show_form(
            step_id="direct",
            data_schema=self.add_suggested_values_to_schema(DIRECT_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_direct_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adoption and the address the sensor should connect to."""
        info = self._direct_info
        assert info is not None
        host = self._direct_data[CONF_HOST]
        if user_input is not None:
            return self.async_create_entry(
                title=f"UP Air Quality {info.mac[-4:]}",
                data={
                    **self._direct_data,
                    CONF_CONNECTION_TYPE: CONNECTION_DIRECT,
                    CONF_MAC: info.mac,
                    CONF_CONSOLE_HOST: user_input[CONF_CONSOLE_HOST],
                    CONF_FOLLOW_SOURCE_IP: user_input[CONF_CONSOLE_HOST]
                    == self._suggested_console_host,
                    CONF_TOKEN: str(uuid.uuid4()),
                    CONF_FIRMWARE_VERSION: info.firmware_version,
                    CONF_ADOPTED: False,
                },
            )

        try:
            source_ip = await network.async_get_source_ip(self.hass, target_ip=host)
        except Exception:  # noqa: BLE001 - only a suggestion
            source_ip = None
        self._suggested_console_host = source_ip
        return self.async_show_form(
            step_id="direct_confirm",
            data_schema=self.add_suggested_values_to_schema(
                DIRECT_CONFIRM_SCHEMA, {CONF_CONSOLE_HOST: source_ip}
            ),
            description_placeholders={
                CONF_HOST: host,
                CONF_MAC: format_mac(info.mac),
                CONF_FIRMWARE_VERSION: info.firmware_version or "?",
            },
        )

    def _connected_via_console(self, mac: str) -> bool:
        """Return whether a console entry currently reads this sensor."""
        for entry in self._async_current_entries(include_ignore=False):
            if is_direct(entry) or entry.state is not ConfigEntryState.LOADED:
                continue
            sensor = entry.runtime_data.data.get(mac)
            if sensor is not None and sensor.is_connected:
                return True
        return False

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a reauthentication request."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, **user_input}
            _, error = await self._async_fetch(data)
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_USERNAME: entry.data[CONF_USERNAME]}
            ),
            description_placeholders={CONF_HOST: entry.data[CONF_HOST]},
            errors=errors,
        )

    async def _async_fetch(
        self, data: dict[str, Any]
    ) -> tuple[dict[str, AirQualitySensor], str | None]:
        client = create_client(self.hass, data)
        try:
            return await client.get_air_quality_sensors(), None
        except InvalidAuth:
            return {}, "invalid_auth"
        except CannotConnect:
            return {}, "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error")
            return {}, "unknown"


def _unique_id(data: dict[str, Any], sensors: dict[str, AirQualitySensor]) -> str:
    for sensor in sensors.values():
        if sensor.nvr_mac:
            return format_mac(sensor.nvr_mac)
    return str(data[CONF_HOST])
