"""Client for the HTTPS API a UP-AirQuality sensor exposes on port 8080.

The API can identify, adopt and locate the sensor, but returns no readings:
those are pushed to the console the sensor was adopted to (see ``server``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import json
import re
from typing import Any

import aiohttp

from ..api import CannotConnect, InvalidAuth

SENSOR_PORT = 8080
CONSOLE_PORT = 7442
DEFAULT_USERNAME = "ubnt"
DEFAULT_PASSWORD = "ubnt"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)

_FIRMWARE_RE = re.compile(r"v(\d+\.\d+\.\d+)")


def normalize_mac(value: str) -> str:
    """Return a MAC as 12 upper-case hex digits, the format Protect uses."""
    return re.sub(r"[^0-9A-Fa-f]", "", value).upper()


@dataclass(frozen=True, slots=True)
class SensorInfo:
    """Identity of a sensor, from ``/api/info``."""

    mac: str
    model: str
    firmware_version: str | None
    firmware_build: str | None
    sysid: str | None
    uptime: int | None


def parse_info(raw: dict[str, Any]) -> SensorInfo:
    """Parse an ``/api/info`` response."""
    build = raw.get("version")
    match = _FIRMWARE_RE.search(build) if isinstance(build, str) else None
    return SensorInfo(
        mac=normalize_mac(str(raw["mac"])),
        model=str(raw.get("type") or ""),
        firmware_version=match.group(1) if match else None,
        firmware_build=build if isinstance(build, str) else None,
        sysid=raw.get("sysid"),
        uptime=raw.get("uptime"),
    )


class SensorClient:
    """Talk to one sensor's local HTTPS API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        username: str = DEFAULT_USERNAME,
        password: str = DEFAULT_PASSWORD,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._base_url = f"https://{host}:{SENSOR_PORT}"
        self._username = username
        self._password = password

    async def get_info(self) -> SensorInfo:
        """Return the sensor's identity."""
        data = await self._post("/api/info", {})
        if not isinstance(data, dict) or "mac" not in data:
            raise CannotConnect("Unexpected /api/info response")
        return parse_info(data)

    async def adopt(
        self, console_host: str, token: str, *, console_port: int = CONSOLE_PORT
    ) -> None:
        """Make the sensor report to ``wss://console_host:console_port/``."""
        await self._post(
            "/api/adopt",
            {
                "protocol": "wss",
                "hosts": [f"{console_host}:{console_port}"],
                "token": token,
            },
        )

    async def locate(self, duration: timedelta = timedelta(seconds=10)) -> None:
        """Blink the sensor's LED."""
        await self._post(
            "/api/locate",
            {
                "isIndicatorEnabled": True,
                "duration": int(duration.total_seconds() * 1000),
            },
        )

    async def _post(self, path: str, payload: dict[str, Any]) -> Any:
        body = {"username": self._username, "password": self._password, **payload}
        try:
            # The sensor uses a self-signed certificate generated per device.
            response = await self._session.post(
                f"{self._base_url}{path}",
                json=body,
                ssl=False,
                timeout=REQUEST_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(str(err)) from err
        async with response:
            if response.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                raise InvalidAuth
            if response.status != HTTPStatus.OK:
                raise CannotConnect(f"{path} returned HTTP {response.status}")
            text = await response.text()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError as err:
            raise CannotConnect(f"Invalid JSON from {path}") from err
