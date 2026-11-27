"""Sensor platform for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    CONCENTRATION_PARTS_PER_MILLION,
    PERCENTAGE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import AirQualitySensor, Reading
from .const import AIR_QUALITY_MODEL, DOMAIN, MANUFACTURER
from .coordinator import AirQualityCoordinator, UnifiAirQualityConfigEntry

PARALLEL_UPDATES = 0

# Keys are the metric names under ``airQuality`` in the private sensor payload.
SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="aqi",
        device_class=SensorDeviceClass.AQI,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="co2",
        device_class=SensorDeviceClass.CO2,
        native_unit_of_measurement=CONCENTRATION_PARTS_PER_MILLION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="pm1p0",
        device_class=SensorDeviceClass.PM1,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="pm2p5",
        device_class=SensorDeviceClass.PM25,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="pm4p0",
        device_class=SensorDeviceClass.PM4,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="pm10p0",
        device_class=SensorDeviceClass.PM10,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="voc",
        translation_key="voc_index",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="nox",
        translation_key="nox_index",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    # Unit not shown in the Protect UI, so it is reported without one.
    SensorEntityDescription(
        key="tvoc",
        translation_key="tvoc",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="vape",
        translation_key="vape",
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiAirQualityConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up air quality sensors."""
    coordinator = entry.runtime_data
    known: set[tuple[str, str]] = set()

    @callback
    def _add_new_entities() -> None:
        new: list[UnifiAirQualitySensorEntity] = []
        for mac, sensor in coordinator.data.items():
            for description in SENSOR_DESCRIPTIONS:
                key = (mac, description.key)
                if key in known or not _should_create(sensor, description.key):
                    continue
                known.add(key)
                new.append(UnifiAirQualitySensorEntity(coordinator, mac, description))
        if new:
            async_add_entities(new)

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))


def _should_create(sensor: AirQualitySensor, metric: str) -> bool:
    return metric in sensor.readings and sensor.is_metric_enabled(metric)


class UnifiAirQualitySensorEntity(
    CoordinatorEntity[AirQualityCoordinator], SensorEntity
):
    """One air quality metric of a UP-AirQuality sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AirQualityCoordinator,
        mac: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._mac = mac
        formatted_mac = format_mac(mac)
        self._attr_unique_id = f"{formatted_mac}_{description.key}"
        sensor = coordinator.data[mac]
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, formatted_mac)},
            identifiers={(DOMAIN, formatted_mac)},
            manufacturer=MANUFACTURER,
            model=AIR_QUALITY_MODEL,
            name=sensor.name,
            sw_version=sensor.firmware_version,
        )

    @property
    def available(self) -> bool:
        """Return True if the sensor is connected and reports the metric."""
        sensor = self.coordinator.data.get(self._mac)
        return (
            super().available
            and sensor is not None
            and sensor.is_connected
            and self.entity_description.key in sensor.readings
        )

    @property
    def native_value(self) -> float | None:
        """Return the reading."""
        reading = self._reading
        return reading.value if reading else None

    @property
    def extra_state_attributes(self) -> dict[str, str | None] | None:
        """Return the Protect status for the reading (not in direct mode)."""
        reading = self._reading
        if reading is None or reading.status is None:
            return None
        return {"status": reading.status}

    @property
    def _reading(self) -> Reading | None:
        sensor = self.coordinator.data.get(self._mac)
        return sensor.readings.get(self.entity_description.key) if sensor else None
