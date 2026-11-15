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

## Development

```bash
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python pytest-homeassistant-custom-component pytest-cov ruff
.venv/bin/python -m pytest --cov=custom_components.unifi_air_quality --cov-report=term-missing
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```
