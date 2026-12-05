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

# Config entry data. Entries without CONF_CONNECTION_TYPE use the console.
CONF_CONNECTION_TYPE = "connection_type"
CONNECTION_CONSOLE = "console"
CONNECTION_DIRECT = "direct"

# Direct mode (no Protect): Home Assistant adopts the sensor itself.
CONF_ADOPTED = "adopted"
CONF_CONSOLE_HOST = "console_host"
CONF_FIRMWARE_VERSION = "firmware_version"
# False when the address was typed in rather than the suggested one, for
# example the Docker host's IP. Such an address is kept as it is instead of
# following Home Assistant's own address. Entries without it follow.
CONF_FOLLOW_SOURCE_IP = "follow_source_ip"
CONF_RING_LED_BRIGHTNESS = "ring_led_brightness"
CONF_TOKEN = "token"

# A sensor still adopted to Home Assistant reconnects within seconds. Report
# it as not connected (a repair issue) once it has been away this long.
NOT_CONNECTED_GRACE_PERIOD = timedelta(seconds=90)
# How often to check the connection and whether Home Assistant's IP changed.
CONNECTION_CHECK_INTERVAL = timedelta(minutes=5)
