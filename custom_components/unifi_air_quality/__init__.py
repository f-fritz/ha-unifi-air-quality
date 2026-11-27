"""The UniFi Protect Air Quality integration."""

from __future__ import annotations

from aiohttp import CookieJar
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import UnifiAirQualityClient
from .const import CONF_CONNECTION_TYPE, CONNECTION_DIRECT, DEFAULT_VERIFY_SSL
from .coordinator import UnifiAirQualityConfigEntry, UnifiAirQualityCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]
# Settings and re-adoption need Home Assistant to be the sensor's console.
DIRECT_PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.NUMBER, Platform.SENSOR]


def create_client(
    hass: HomeAssistant, data: dict[str, object]
) -> UnifiAirQualityClient:
    """Create a client with its own cookie jar for the console."""
    # The console is usually addressed by IP, and aiohttp's default jar drops
    # cookies set by IP hosts.
    session = async_create_clientsession(
        hass,
        verify_ssl=bool(data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)),
        cookie_jar=CookieJar(unsafe=True),
    )
    return UnifiAirQualityClient(
        session,
        str(data[CONF_HOST]),
        str(data[CONF_USERNAME]),
        str(data[CONF_PASSWORD]),
    )


def is_direct(entry: UnifiAirQualityConfigEntry) -> bool:
    """Return whether the entry reads a sensor without Protect."""
    return entry.data.get(CONF_CONNECTION_TYPE) == CONNECTION_DIRECT


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiAirQualityConfigEntry
) -> bool:
    """Set up UniFi Protect Air Quality from a config entry."""
    if is_direct(entry):
        await _async_setup_direct(hass, entry)
    else:
        coordinator = UnifiAirQualityCoordinator(
            hass, entry, create_client(hass, dict(entry.data))
        )
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    return True


def _platforms(entry: UnifiAirQualityConfigEntry) -> list[Platform]:
    return DIRECT_PLATFORMS if is_direct(entry) else PLATFORMS


async def _async_setup_direct(
    hass: HomeAssistant, entry: UnifiAirQualityConfigEntry
) -> None:
    # Imported here so console-only setups don't load the listener code.
    from .direct_coordinator import (
        DirectCoordinator,
        async_acquire_server,
        create_sensor_client,
    )

    server = await async_acquire_server(hass)
    coordinator = DirectCoordinator(
        hass, entry, server, create_sensor_client(hass, dict(entry.data))
    )
    entry.runtime_data = coordinator
    coordinator.async_start()


async def async_unload_entry(
    hass: HomeAssistant, entry: UnifiAirQualityConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(
        entry, _platforms(entry)
    )
    if unloaded and is_direct(entry):
        from .direct_coordinator import async_release_server

        await async_release_server(hass)
    return unloaded
