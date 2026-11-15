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
from .const import DEFAULT_VERIFY_SSL
from .coordinator import UnifiAirQualityConfigEntry, UnifiAirQualityCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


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


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiAirQualityConfigEntry
) -> bool:
    """Set up UniFi Protect Air Quality from a config entry."""
    coordinator = UnifiAirQualityCoordinator(
        hass, entry, create_client(hass, dict(entry.data))
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: UnifiAirQualityConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
