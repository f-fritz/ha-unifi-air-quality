"""Direct mode: read UP-AirQuality sensors without a UniFi Protect console.

Home Assistant adopts the sensor through the sensor's own HTTPS API
(``client``) and then acts as its console: the sensor connects to a
WebSocket listener (``server``) and pushes readings (``protocol``).

The protocol is undocumented. It follows the reverse-engineering notes in
https://github.com/ToasteezStudio/up-airquality (docs/PROTOCOL.md) and
https://github.com/RAR/up-air-teardown, checked against a sensor on firmware
1.0.12 and 1.0.19. No code from those projects is used.
"""
