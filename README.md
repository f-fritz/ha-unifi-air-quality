# UniFi Protect Air Quality

A Home Assistant custom integration that exposes the readings of the Ubiquiti
**UP-AirQuality** sensor (AQI, CO₂, PM1/2.5/4/10, VOC index, NOx index, TVOC,
vape, temperature, humidity).

The core `unifiprotect` integration uses the official UniFi Protect
Integration API, which does not include these readings yet (checked up to API
spec 7.4.99). This integration reads them from the console's private API instead.
It works alongside `unifiprotect` and should become unnecessary once Ubiquiti
adds air quality to the public API.

> **Unofficial and private API.** This integration uses undocumented endpoints
> (`/api/auth/login`, `/proxy/protect/api/sensors`), and a Protect update can
> break it without warning.

## Installation

**HACS:** add this repository as a custom repository (category *Integration*)
and install it.

**Manual:** copy `custom_components/unifi_air_quality` into your Home
Assistant `config/custom_components/` folder.

Restart Home Assistant afterwards.

## Setup

1. In UniFi OS, create a dedicated user: **Admins & Users → Add**, enable
   **Restrict to local access only**, and grant only **Protect: View Only**.
   The integration only reads data, so it doesn't need more rights. The account
   must not use MFA.
2. In Home Assistant: **Settings → Devices & services → Add integration →
   UniFi Protect Air Quality**, then enter the console's host and that user's
   credentials. Leave *Verify SSL certificate* off unless the console has a
   trusted certificate.

The console is polled every 60 seconds. If the password changes, Home
Assistant asks you to sign in again.

## Entities

| Entity       | Unit  | Notes                                       |
| ------------ | ----- | ------------------------------------------- |
| Air quality index | –     | 0–500                                       |
| Carbon dioxide    | ppm   |                                             |
| PM1 / PM2.5 / PM4 / PM10 | µg/m³ |                                 |
| Temperature  | °C    |                                             |
| Humidity     | %     |                                             |
| VOC index    | –     | 1–500                                       |
| NOx index    | –     |                                             |
| TVOC         | –     | Protect doesn't show a unit                 |
| Vape         | –     |                                             |

Each entity has a `status` attribute with Protect's rating for the reading
(`neutral`, `safe`, `low`, `high`, …). A metric that is disabled in the
sensor's Protect settings gets no entity.

The entities belong to their own device, not to the device that
`unifiprotect` creates for the same sensor. Home Assistant's device registry
keeps devices separate per integration.

## Without UniFi Protect (in development)

A second mode for sites with no Protect console is in progress on the
`feat/direct-mode` branch. Home Assistant adopts the sensor itself and acts as
its console. The sensor has no API that returns readings; after adoption it
connects to Home Assistant on TCP 7442 and pushes a reading every 15 seconds.

Status: works in tests, not yet tried on real hardware from Home Assistant.

- [x] Protocol, sensor HTTPS client and console listener
  (`custom_components/unifi_air_quality/direct/`), with tests based on a
  capture from a sensor on firmware 1.0.12
- [x] Setup option *Directly, without UniFi Protect*, a push coordinator and
  one shared listener on TCP 7442
- [x] A sensor that stays disconnected gets a repair issue with a button to
  adopt it again. Home Assistant re-adopts on its own only when its own IP
  address changed
- [ ] Test on real hardware, docs for Docker setups (publish port 7442)

Setup: **Add integration → UniFi Protect Air Quality → Directly, without
UniFi Protect**. Enter the sensor's IP address (give it a DHCP reservation)
and keep the default login `ubnt`/`ubnt` for a new or factory-reset sensor.
Then confirm the Home Assistant address the sensor should connect to. Entities
appear with the first reading, about 15 seconds later, and are unavailable
while the sensor is offline or warming up after a reboot (about 50 seconds).

Same entities as the Protect mode, minus the `status` attribute, which is a
Protect rating. A sensor reports to one console at a time: adopting it in this
mode removes it from Protect.

**Moving a sensor back to UniFi Protect:** first disable or delete its entry
in Home Assistant (Settings → Devices & services → UniFi Protect Air Quality →
⋮ on the sensor's entry). Disabling a single entity is not enough. Then
factory-reset the sensor (hold the button 5–10 s) and adopt it in Protect.

Firmware updates need Protect: adopt the sensor there, update, and move it
back. Direct mode has only been tested with firmware 1.0.12.

The protocol is undocumented. This work relies on the reverse-engineering
notes in
[ToasteezStudio/up-airquality](https://github.com/ToasteezStudio/up-airquality)
([`docs/PROTOCOL.md`](https://github.com/ToasteezStudio/up-airquality/blob/main/docs/PROTOCOL.md))
and [RAR/up-air-teardown](https://github.com/RAR/up-air-teardown). It was then
checked against real hardware with a separate probe script. No code from those
projects is used; ToasteezStudio/up-airquality is under the PolyForm
Noncommercial licence.

## Development

```bash
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python pytest-homeassistant-custom-component pytest-cov ruff
.venv/bin/python -m pytest --cov=custom_components.unifi_air_quality --cov-report=term-missing
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```
