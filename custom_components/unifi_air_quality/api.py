"""Minimal client for the UniFi Protect private sensors endpoint."""

from __future__ import annotations

from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import aiohttp

from .const import AIR_QUALITY_MODEL

LOGIN_PATH = "/api/auth/login"
SENSORS_PATH = "/proxy/protect/api/sensors"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)


class UnifiAirQualityError(Exception):
    """Base error for the UniFi Protect Air Quality client."""


class CannotConnect(UnifiAirQualityError):
    """The console could not be reached or returned an unexpected response."""


class InvalidAuth(UnifiAirQualityError):
    """The console rejected the credentials."""


@dataclass(frozen=True, slots=True)
class Reading:
    """One air quality metric as reported by Protect."""

    value: float | None
    status: str | None


@dataclass(frozen=True, slots=True)
class AirQualitySensor:
    """Parsed UP-AirQuality sensor."""

    id: str
    mac: str
    name: str
    nvr_mac: str | None
    firmware_version: str | None
    is_connected: bool
    readings: dict[str, Reading] = field(default_factory=dict)
    enabled: dict[str, bool] = field(default_factory=dict)

    def is_metric_enabled(self, metric: str) -> bool:
        """Return whether Protect has the metric enabled (default True)."""
        return self.enabled.get(metric, True)


def parse_sensor(raw: dict[str, Any]) -> AirQualitySensor:
    """Parse a raw private-API sensor payload."""
    readings: dict[str, Reading] = {}
    for metric, reading in (raw.get("airQuality") or {}).items():
        if isinstance(reading, dict):
            readings[metric] = Reading(
                value=reading.get("value"), status=reading.get("status")
            )

    enabled: dict[str, bool] = {}
    for key, settings in (raw.get("airQualitySettings") or {}).items():
        if (
            key.endswith("Settings")
            and isinstance(settings, dict)
            and "isEnabled" in settings
        ):
            enabled[key.removesuffix("Settings")] = bool(settings["isEnabled"])

    return AirQualitySensor(
        id=raw["id"],
        mac=raw["mac"],
        name=raw.get("displayName") or raw.get("name") or raw["mac"],
        nvr_mac=raw.get("nvrMac"),
        firmware_version=raw.get("firmwareVersion"),
        is_connected=raw.get("state") == "CONNECTED",
        readings=readings,
        enabled=enabled,
    )


class UnifiAirQualityClient:
    """Read UP-AirQuality sensors from a UniFi OS console."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        username: str,
        password: str,
    ) -> None:
        """Initialize the client; the session must accept cookies for IP hosts."""
        self._session = session
        self._base_url = f"https://{host}"
        self._username = username
        self._password = password
        self._logged_in = False

    async def login(self) -> None:
        """Log in and store the session cookie."""
        try:
            response = await self._session.post(
                f"{self._base_url}{LOGIN_PATH}",
                json={
                    "username": self._username,
                    "password": self._password,
                    "rememberMe": True,
                },
                timeout=REQUEST_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(str(err)) from err
        async with response:
            if response.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                raise InvalidAuth
            if response.status != HTTPStatus.OK:
                raise CannotConnect(f"Login returned HTTP {response.status}")
        self._logged_in = True

    async def get_air_quality_sensors(self) -> dict[str, AirQualitySensor]:
        """Return UP-AirQuality sensors keyed by MAC."""
        raw_sensors = await self._get_sensors()
        sensors: dict[str, AirQualitySensor] = {}
        for raw in raw_sensors:
            if raw.get("type") != AIR_QUALITY_MODEL or "mac" not in raw:
                continue
            sensor = parse_sensor(raw)
            sensors[sensor.mac] = sensor
        return sensors

    async def _get_sensors(self) -> list[dict[str, Any]]:
        if not self._logged_in:
            await self.login()
        try:
            return await self._request_sensors()
        except InvalidAuth:
            # The session cookie expired; log in again once.
            await self.login()
            return await self._request_sensors()

    async def _request_sensors(self) -> list[dict[str, Any]]:
        try:
            response = await self._session.get(
                f"{self._base_url}{SENSORS_PATH}", timeout=REQUEST_TIMEOUT
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(str(err)) from err
        async with response:
            if response.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                self._logged_in = False
                raise InvalidAuth
            if response.status != HTTPStatus.OK:
                raise CannotConnect(f"Sensors returned HTTP {response.status}")
            try:
                data = await response.json(content_type=None)
            except ValueError as err:
                raise CannotConnect("Invalid JSON from console") from err
        if not isinstance(data, list):
            raise CannotConnect("Unexpected sensors payload")
        return data
