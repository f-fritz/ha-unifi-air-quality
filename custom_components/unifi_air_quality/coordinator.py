"""Coordinator for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AirQualitySensor, CannotConnect, InvalidAuth, UnifiAirQualityClient
from .const import DOMAIN, LOGGER, SCAN_INTERVAL

# Both the console (polling) and the direct (push) coordinator provide this.
type AirQualityCoordinator = DataUpdateCoordinator[dict[str, AirQualitySensor]]
type UnifiAirQualityConfigEntry = ConfigEntry[AirQualityCoordinator]


class UnifiAirQualityCoordinator(DataUpdateCoordinator[dict[str, AirQualitySensor]]):
    """Poll the console for UP-AirQuality readings."""

    config_entry: UnifiAirQualityConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: UnifiAirQualityConfigEntry,
        client: UnifiAirQualityClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> dict[str, AirQualitySensor]:
        try:
            return await self.client.get_air_quality_sensors()
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except CannotConnect as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
