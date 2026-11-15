"""Constants for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from datetime import timedelta
import logging

DOMAIN = "unifi_air_quality"
LOGGER = logging.getLogger(__package__)

DEFAULT_VERIFY_SSL = False
SCAN_INTERVAL = timedelta(seconds=60)

AIR_QUALITY_MODEL = "UP-AirQuality"
MANUFACTURER = "Ubiquiti"
