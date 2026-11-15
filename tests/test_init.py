"""Tests for UniFi Protect Air Quality setup and coordinator errors."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.unifi_air_quality.api import UnifiAirQualityClient

from .conftest import LOGIN_URL, SENSORS_URL


@pytest.mark.usefixtures("mock_console")
async def test_setup_and_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the entry loads and unloads."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retry_on_connection_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test an unreachable console schedules a retry."""
    aioclient_mock.post(LOGIN_URL, exc=TimeoutError)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_auth_failure_starts_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test rejected credentials start a reauth flow."""
    aioclient_mock.post(LOGIN_URL, status=401)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_relogin_on_expired_session(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list[dict[str, Any]],
) -> None:
    """Test the client logs in again once when the session cookie expired."""
    responses = iter([401, 200])

    async def sensors_handler(method: str, url: Any, data: Any) -> Any:
        status = next(responses)
        return AiohttpClientMockResponse(
            method, url, status=status, json=sensors_payload if status == 200 else {}
        )

    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, side_effect=sensors_handler)
    client = UnifiAirQualityClient(
        async_get_clientsession(hass), "192.168.1.1", "viewer", "secret"
    )

    sensors = await client.get_air_quality_sensors()

    assert list(sensors) == ["AABBCCDDEEFF"]
    logins = [c for c in aioclient_mock.mock_calls if c[0] == "POST"]
    assert len(logins) == 2
