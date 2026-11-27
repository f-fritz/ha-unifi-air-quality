"""Tests for the direct-mode sensor HTTPS client."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.unifi_air_quality.api import CannotConnect, InvalidAuth
from custom_components.unifi_air_quality.direct.client import (
    SensorClient,
    normalize_mac,
    parse_info,
)

SENSOR = "192.168.1.50"
BASE = f"https://{SENSOR}:8080"
INFO = json.loads(
    (Path(__file__).parent / "fixtures" / "direct_session.json").read_text()
)["info"]


@pytest.fixture
async def client(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> SensorClient:
    """Return a client using the mocked session."""
    return SensorClient(async_get_clientsession(hass), SENSOR)


def test_normalize_mac() -> None:
    """MACs are stored like Protect stores them."""
    assert normalize_mac("02:00:00:00:00:01") == "020000000001"
    assert normalize_mac("020000000001") == "020000000001"


def test_parse_info() -> None:
    """The firmware build string is reduced to Protect's version format."""
    info = parse_info(INFO)
    assert info.mac == "AABBCCDDEEFF"
    assert info.model == "UP-AirQuality"
    assert info.firmware_version == "1.0.12"
    assert info.firmware_build == INFO["version"]
    assert info.uptime == 203


async def test_get_info(
    client: SensorClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """get_info posts the default credentials."""
    aioclient_mock.post(f"{BASE}/api/info", json=INFO)
    info = await client.get_info()
    assert info.mac == "AABBCCDDEEFF"
    _, _, body, _ = aioclient_mock.mock_calls[0]
    assert body == {"username": "ubnt", "password": "ubnt"}


async def test_adopt(client: SensorClient, aioclient_mock: AiohttpClientMocker) -> None:
    """adopt points the sensor at the console over wss."""
    aioclient_mock.post(f"{BASE}/api/adopt", json={})
    await client.adopt("192.168.1.10", "token-1")
    _, _, body, _ = aioclient_mock.mock_calls[0]
    assert body == {
        "username": "ubnt",
        "password": "ubnt",
        "protocol": "wss",
        "hosts": ["192.168.1.10:7442"],
        "token": "token-1",
    }


async def test_locate(
    client: SensorClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """locate sends the duration in milliseconds."""
    aioclient_mock.post(f"{BASE}/api/locate", text="")
    await client.locate(timedelta(seconds=3))
    _, _, body, _ = aioclient_mock.mock_calls[0]
    assert body["isIndicatorEnabled"] is True
    assert body["duration"] == 3000


@pytest.mark.parametrize(
    ("mock", "error"),
    [
        ({"status": 401}, InvalidAuth),
        ({"status": 500}, CannotConnect),
        ({"text": "not json"}, CannotConnect),
        ({"json": []}, CannotConnect),
        ({"exc": aiohttp.ClientError("boom")}, CannotConnect),
        ({"exc": TimeoutError()}, CannotConnect),
    ],
)
async def test_get_info_errors(
    client: SensorClient,
    aioclient_mock: AiohttpClientMocker,
    mock: dict,
    error: type[Exception],
) -> None:
    """Errors map to the integration's exceptions."""
    aioclient_mock.post(f"{BASE}/api/info", **mock)
    with pytest.raises(error):
        await client.get_info()
