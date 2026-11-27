"""Tests for the UniFi Protect Air Quality config flow."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.unifi_air_quality.const import DOMAIN

from .conftest import ENTRY_DATA, HOST, LOGIN_URL, NVR_UNIQUE_ID, SENSORS_URL

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def _console_flow(hass: HomeAssistant, data: dict | None = None) -> dict:
    """Start a flow, pick the console option, and submit ``data`` if given."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["console", "direct"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "console"}
    )
    assert result["step_id"] == "console"
    if data is None:
        return result
    return await hass.config_entries.flow.async_configure(result["flow_id"], data)


@pytest.mark.usefixtures("mock_console")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test a successful user flow."""
    result = await _console_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], ENTRY_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == NVR_UNIQUE_ID


@pytest.mark.parametrize(
    ("login_kwargs", "error"),
    [
        ({"status": 401}, "invalid_auth"),
        ({"status": 500}, "cannot_connect"),
        ({"exc": TimeoutError}, "cannot_connect"),
    ],
)
async def test_user_flow_errors_then_recover(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list,
    login_kwargs: dict,
    error: str,
) -> None:
    """Test login errors are shown and the flow can recover."""
    aioclient_mock.post(LOGIN_URL, **login_kwargs)
    result = await _console_flow(hass, ENTRY_DATA)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], ENTRY_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("sensors_kwargs", "error"),
    [
        ({"status": 502}, "cannot_connect"),
        ({"text": "not json"}, "cannot_connect"),
        ({"json": {"error": "x"}}, "cannot_connect"),
        ({"exc": TimeoutError}, "cannot_connect"),
        ({"status": 403}, "invalid_auth"),
    ],
)
async def test_user_flow_sensor_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_kwargs: dict,
    error: str,
) -> None:
    """Test sensor endpoint failures map to form errors."""
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, **sensors_kwargs)
    result = await _console_flow(hass, ENTRY_DATA)
    assert result["errors"] == {"base": error}


async def test_user_flow_unknown_error(hass: HomeAssistant) -> None:
    """Test an unexpected exception maps to unknown."""
    with patch(
        "custom_components.unifi_air_quality.api.UnifiAirQualityClient.get_air_quality_sensors",
        side_effect=RuntimeError,
    ):
        result = await _console_flow(hass, ENTRY_DATA)
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_no_devices(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the flow aborts without a UP-AirQuality sensor."""
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(
        SENSORS_URL, json=[{"id": "1", "mac": "001122334455", "type": "UFP-SENSE"}]
    )
    result = await _console_flow(hass, ENTRY_DATA)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_flow_unique_id_falls_back_to_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, sensors_payload: list
) -> None:
    """Test the host is the unique ID when the payload has no NVR MAC."""
    del sensors_payload[0]["nvrMac"]
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    result = await _console_flow(hass, ENTRY_DATA)
    assert result["result"].unique_id == HOST


@pytest.mark.usefixtures("mock_console")
async def test_user_flow_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the same console can't be added twice."""
    config_entry.add_to_hass(hass)
    result = await _console_flow(hass, ENTRY_DATA)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list,
    config_entry: MockConfigEntry,
) -> None:
    """Test reauth shows errors, then stores the new credentials."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    aioclient_mock.post(LOGIN_URL, status=401)
    new_creds = {CONF_USERNAME: "viewer2", CONF_PASSWORD: "new-secret"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], new_creds
    )
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], new_creds
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_PASSWORD] == "new-secret"
    assert config_entry.data[CONF_USERNAME] == "viewer2"
