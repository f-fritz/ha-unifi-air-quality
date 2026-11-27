"""Button platform: actions on a sensor in direct mode."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import CONF_HOST, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import UnifiAirQualityConfigEntry
from .direct_coordinator import DirectCoordinator
from .entity import sensor_device_info

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiAirQualityConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the actions of a sensor that Home Assistant adopted."""
    coordinator = entry.runtime_data
    if isinstance(coordinator, DirectCoordinator):
        async_add_entities([ReadoptButton(coordinator)])


class ReadoptButton(ButtonEntity):
    """Point the sensor at Home Assistant again.

    For a sensor that was adopted by another console that kept the default
    login, such as the probe script. A sensor adopted by UniFi Protect has a
    new login and must be factory-reset instead. Available while the sensor
    is disconnected, which is when it is needed.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "readopt"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: DirectCoordinator) -> None:
        """Initialize the entity."""
        self._coordinator = coordinator
        self._attr_unique_id = f"{format_mac(coordinator.mac)}_readopt"
        self._attr_device_info = sensor_device_info(coordinator.data[coordinator.mac])

    async def async_press(self) -> None:
        """Adopt the sensor."""
        if (error := await self._coordinator.async_readopt()) is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"readopt_{error}",
                translation_placeholders={
                    CONF_HOST: str(self._coordinator.config_entry.data[CONF_HOST])
                },
            )
