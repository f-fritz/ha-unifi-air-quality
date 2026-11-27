"""Shared entity helpers for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)

from .api import AirQualitySensor
from .const import AIR_QUALITY_MODEL, DOMAIN, MANUFACTURER


def sensor_device_info(sensor: AirQualitySensor) -> DeviceInfo:
    """Return the device of a UP-AirQuality sensor."""
    formatted_mac = format_mac(sensor.mac)
    return DeviceInfo(
        connections={(CONNECTION_NETWORK_MAC, formatted_mac)},
        identifiers={(DOMAIN, formatted_mac)},
        manufacturer=MANUFACTURER,
        model=AIR_QUALITY_MODEL,
        name=sensor.name,
        sw_version=sensor.firmware_version,
    )
