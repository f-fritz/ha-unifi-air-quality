"""Fixtures for UniFi Protect Air Quality tests."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.unifi_air_quality.const import DOMAIN

HOST = "192.168.1.1"
LOGIN_URL = f"https://{HOST}/api/auth/login"
SENSORS_URL = f"https://{HOST}/proxy/protect/api/sensors"
ENTRY_DATA = {
    CONF_HOST: HOST,
    CONF_USERNAME: "viewer",
    CONF_PASSWORD: "secret",
    CONF_VERIFY_SSL: False,
}
NVR_UNIQUE_ID = "11:22:33:44:55:66"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations in every test."""


@pytest.fixture
def sensors_payload() -> list[dict[str, Any]]:
    """Return the scrubbed private-API sensors payload."""
    return json.loads((Path(__file__).parent / "fixtures" / "sensors.json").read_text())


@pytest.fixture
def mock_console(
    aioclient_mock: AiohttpClientMocker, sensors_payload: list[dict[str, Any]]
) -> AiohttpClientMocker:
    """Mock a console that accepts the login and serves the fixture."""
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    return aioclient_mock


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry."""
    return MockConfigEntry(
        domain=DOMAIN, title=HOST, data=ENTRY_DATA, unique_id=NVR_UNIQUE_ID
    )


@pytest.fixture
def mock_setup_entry() -> Generator[None]:
    """Skip entry setup in config flow tests."""
    with patch(
        "custom_components.unifi_air_quality.async_setup_entry", return_value=True
    ):
        yield
