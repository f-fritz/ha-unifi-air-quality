"""Number platform: settings of a sensor in direct mode."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import UnifiAirQualityConfigEntry
from .direct_coordinator import DirectCoordinator
from .entity import sensor_device_info

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiAirQualityConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the settings of a sensor that Home Assistant adopted."""
    coordinator = entry.runtime_data
    if isinstance(coordinator, DirectCoordinator):
        async_add_entities([RingLedBrightnessEntity(coordinator)])


class RingLedBrightnessEntity(CoordinatorEntity[DirectCoordinator], NumberEntity):
    """Brightness of the sensor's LED ring.

    The sensor doesn't report it, so the state is the value last set here
    (unknown until then). Home Assistant sends it again whenever the sensor
    connects.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "ring_led_brightness"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: DirectCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{format_mac(coordinator.mac)}_ring_led_brightness"
        self._attr_device_info = sensor_device_info(coordinator.data[coordinator.mac])

    @property
    def available(self) -> bool:
        """Return True while the sensor is connected."""
        sensor = self.coordinator.data.get(self.coordinator.mac)
        return super().available and sensor is not None and sensor.is_connected

    @property
    def native_value(self) -> int | None:
        """Return the brightness last set from Home Assistant."""
        return self.coordinator.ring_led_brightness

    async def async_set_native_value(self, value: float) -> None:
        """Set the brightness."""
        await self.coordinator.async_set_ring_led_brightness(round(value))
