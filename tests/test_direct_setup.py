"""Tests for direct mode in Home Assistant: config flow, setup, adoption."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
from datetime import timedelta
import json
import logging
from pathlib import Path
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.unifi_air_quality import direct_coordinator
from custom_components.unifi_air_quality.const import (
    CONF_ADOPTED,
    CONF_CONNECTION_TYPE,
    CONF_CONSOLE_HOST,
    CONF_FIRMWARE_VERSION,
    CONF_FOLLOW_SOURCE_IP,
    CONF_RING_LED_BRIGHTNESS,
    CONF_TOKEN,
    CONNECTION_CHECK_INTERVAL,
    CONNECTION_DIRECT,
    DOMAIN,
    NOT_CONNECTED_GRACE_PERIOD,
)
from custom_components.unifi_air_quality.direct.protocol import (
    decode_message,
    encode_message,
)
from custom_components.unifi_air_quality.direct_coordinator import DATA_SERVER
from custom_components.unifi_air_quality.repairs import async_create_fix_flow

from .conftest import ENTRY_DATA, NVR_UNIQUE_ID

SESSION = json.loads(
    (Path(__file__).parent / "fixtures" / "direct_session.json").read_text()
)
INFO = SESSION["info"]
HEADERS = {
    k: v
    for k, v in SESSION["headers_after_reboot"].items()
    if k.lower() not in ("sec-websocket-protocol", "user-agent")
}
TIME_SYNC, READING_1, READING_2 = ((m["head"], m["body"]) for m in SESSION["messages"])

SENSOR_HOST = "192.168.1.50"
HA_HOST = "192.168.1.10"
MAC = "AABBCCDDEEFF"
INFO_URL = f"https://{SENSOR_HOST}:8080/api/info"
ADOPT_URL = f"https://{SENSOR_HOST}:8080/api/adopt"
TOKEN = "11111111-2222-3333-4444-555555555555"
DIRECT_DATA = {
    CONF_CONNECTION_TYPE: CONNECTION_DIRECT,
    CONF_HOST: SENSOR_HOST,
    CONF_USERNAME: "ubnt",
    CONF_PASSWORD: "ubnt",
    CONF_MAC: MAC,
    CONF_CONSOLE_HOST: HA_HOST,
    CONF_TOKEN: TOKEN,
    CONF_FIRMWARE_VERSION: "1.0.12",
    CONF_ADOPTED: True,
}


@pytest.fixture
def direct_entry() -> MockConfigEntry:
    """Return an already adopted direct-mode entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="UP Air Quality EEFF",
        data=DIRECT_DATA,
        unique_id="aa:bb:cc:dd:ee:ff",
    )


@pytest.fixture
def mock_sensor_api(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Mock the sensor's HTTPS API."""
    aioclient_mock.post(INFO_URL, json=INFO)
    aioclient_mock.post(ADOPT_URL, json={})
    return aioclient_mock


@pytest.fixture
def free_port() -> Generator[None]:
    """Let the listener pick a free port instead of 7442."""
    with (
        patch.object(direct_coordinator, "LISTEN_HOST", "127.0.0.1"),
        patch.object(direct_coordinator, "LISTEN_PORT", 0),
    ):
        yield


@pytest.fixture
async def sensor_ws() -> AsyncGenerator[aiohttp.ClientSession]:
    """Return a session that plays the sensor's WebSocket side."""
    async with aiohttp.ClientSession() as session:
        yield session


def _adopt_calls(mock: AiohttpClientMocker) -> list:
    return [call for call in mock.mock_calls if str(call[1]) == ADOPT_URL]


async def _connect(hass: HomeAssistant, session: aiohttp.ClientSession):
    port = hass.data[DATA_SERVER].server.port
    return await session.ws_connect(
        f"wss://127.0.0.1:{port}/",
        protocols=("ucp4",),
        headers=HEADERS,
        ssl=False,
    )


async def _wait(hass: HomeAssistant, predicate, rounds: int = 200) -> None:
    for _ in range(rounds):
        await hass.async_block_till_done()
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


# --------------------------------------------------------------------------
# Config flow
# --------------------------------------------------------------------------


async def _direct_flow(hass: HomeAssistant, data: dict | None = None) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "direct"}
    )
    assert result["step_id"] == "direct"
    if data is None:
        return result
    with patch(
        "custom_components.unifi_air_quality.config_flow.network.async_get_source_ip",
        return_value=HA_HOST,
    ):
        return await hass.config_entries.flow.async_configure(result["flow_id"], data)


@pytest.mark.usefixtures("mock_setup_entry", "mock_sensor_api")
async def test_direct_flow(hass: HomeAssistant) -> None:
    """The sensor is identified, then adopted to the suggested address."""
    result = await _direct_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["step_id"] == "direct_confirm"
    assert result["description_placeholders"] == {
        CONF_HOST: SENSOR_HOST,
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_FIRMWARE_VERSION: "1.0.12",
    }
    schema = result["data_schema"].schema
    suggested = next(iter(schema)).description["suggested_value"]
    assert suggested == HA_HOST

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CONSOLE_HOST: HA_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "UP Air Quality EEFF"
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"
    data = dict(result["data"])
    assert len(data.pop(CONF_TOKEN)) == 36
    assert data == {
        CONF_HOST: SENSOR_HOST,
        CONF_USERNAME: "ubnt",
        CONF_PASSWORD: "ubnt",
        CONF_CONNECTION_TYPE: CONNECTION_DIRECT,
        CONF_MAC: MAC,
        CONF_CONSOLE_HOST: HA_HOST,
        CONF_FOLLOW_SOURCE_IP: True,
        CONF_FIRMWARE_VERSION: "1.0.12",
        CONF_ADOPTED: False,
    }


@pytest.mark.usefixtures("mock_setup_entry", "mock_sensor_api")
async def test_direct_flow_typed_address(hass: HomeAssistant) -> None:
    """An address other than the suggested one is not followed later."""
    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CONSOLE_HOST: "192.168.1.5"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CONSOLE_HOST] == "192.168.1.5"
    assert result["data"][CONF_FOLLOW_SOURCE_IP] is False


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("mock", "error"),
    [
        ({"status": 401}, "sensor_invalid_auth"),
        ({"exc": TimeoutError()}, "sensor_cannot_connect"),
    ],
)
async def test_direct_flow_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock: dict, error: str
) -> None:
    """Sensor errors are shown and the flow can recover."""
    aioclient_mock.post(INFO_URL, **mock)
    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    aioclient_mock.post(INFO_URL, json=INFO)
    with patch(
        "custom_components.unifi_air_quality.config_flow.network.async_get_source_ip",
        side_effect=OSError,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: SENSOR_HOST}
        )
    assert result["step_id"] == "direct_confirm"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_direct_flow_unknown_error(hass: HomeAssistant) -> None:
    """Unexpected exceptions map to unknown."""
    with patch(
        "custom_components.unifi_air_quality.direct.client.SensorClient.get_info",
        side_effect=RuntimeError,
    ):
        result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["errors"] == {"base": "unknown"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_direct_flow_not_air_quality(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Other UniFi devices are refused."""
    aioclient_mock.post(INFO_URL, json={**INFO, "type": "UP-Sense"})
    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


@pytest.mark.usefixtures("mock_setup_entry", "mock_sensor_api")
async def test_direct_flow_already_configured_updates_host(
    hass: HomeAssistant,
) -> None:
    """Adding a known sensor again only updates its address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**DIRECT_DATA, CONF_HOST: "192.168.1.99"},
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)
    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == SENSOR_HOST


@pytest.mark.usefixtures("mock_console")
async def test_direct_flow_refuses_sensor_on_console(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A sensor that a set-up Protect console reads is not taken over."""
    console = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=NVR_UNIQUE_ID)
    console.add_to_hass(hass)
    await hass.config_entries.async_setup(console.entry_id)
    assert console.state is ConfigEntryState.LOADED

    aioclient_mock.post(INFO_URL, json=INFO)
    result = await _direct_flow(hass, {CONF_HOST: SENSOR_HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "managed_by_console"


# --------------------------------------------------------------------------
# Setup and runtime, with the real listener on a free port
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_readings_end_to_end(
    hass: HomeAssistant,
    mock_sensor_api: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
    sensor_ws: aiohttp.ClientSession,
    entity_registry: er.EntityRegistry,
) -> None:
    """A connected sensor's readings become entity states."""
    direct_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(direct_entry.entry_id)
    assert direct_entry.state is ConfigEntryState.LOADED
    # Adopted before: no adoption at start-up.
    assert _adopt_calls(mock_sensor_api) == []

    ws = await _connect(hass, sensor_ws)
    await ws.send_bytes(encode_message(*TIME_SYNC))
    reply = decode_message(await ws.receive_bytes(timeout=5))
    assert reply.head["action"] == "timeSync"

    await ws.send_bytes(encode_message(*READING_1))
    await _wait(
        hass, lambda: hass.states.get("sensor.up_air_quality_eeff_carbon_dioxide")
    )

    co2 = hass.states.get("sensor.up_air_quality_eeff_carbon_dioxide")
    assert co2.state == "646"
    assert co2.attributes["unit_of_measurement"] == "ppm"
    assert "status" not in co2.attributes
    assert hass.states.get("sensor.up_air_quality_eeff_vape").state == "0.0"
    entries = er.async_entries_for_config_entry(entity_registry, direct_entry.entry_id)
    assert len([e for e in entries if e.domain == "sensor"]) == 12
    assert {e.entity_id for e in entries if e.domain != "sensor"} == {
        "button.up_air_quality_eeff_adopt_again",
        "number.up_air_quality_eeff_ring_led_brightness",
    }
    assert {e.unique_id for e in entries} >= {"aa:bb:cc:dd:ee:ff_co2"}

    await ws.send_bytes(encode_message(*READING_2))
    await _wait(
        hass,
        lambda: (
            hass.states.get("sensor.up_air_quality_eeff_carbon_dioxide").state == "643"
        ),
    )

    await ws.close()
    await _wait(
        hass,
        lambda: (
            hass.states.get("sensor.up_air_quality_eeff_carbon_dioxide").state
            == STATE_UNAVAILABLE
        ),
    )

    assert await hass.config_entries.async_unload(direct_entry.entry_id)
    assert DATA_SERVER not in hass.data


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_unavailable_after_reconnect_until_reading(
    hass: HomeAssistant,
    mock_sensor_api: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
    sensor_ws: aiohttp.ClientSession,
) -> None:
    """Old values are not shown while a rebooted sensor warms up."""
    direct_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(direct_entry.entry_id)
    entity = "sensor.up_air_quality_eeff_carbon_dioxide"

    ws = await _connect(hass, sensor_ws)
    await ws.send_bytes(encode_message(*READING_1))
    await _wait(hass, lambda: (s := hass.states.get(entity)) and s.state == "646")

    second = await _connect(hass, sensor_ws)
    await _wait(hass, lambda: hass.states.get(entity).state == STATE_UNAVAILABLE)
    await second.send_bytes(encode_message(*READING_2))
    await _wait(hass, lambda: hass.states.get(entity).state == "643")

    await ws.close()
    await second.close()
    await hass.config_entries.async_unload(direct_entry.entry_id)


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_new_entry_is_adopted_and_ip_change_stored(
    hass: HomeAssistant,
    mock_sensor_api: AiohttpClientMocker,
    sensor_ws: aiohttp.ClientSession,
) -> None:
    """A new entry adopts right away; connecting marks it adopted."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="UP Air Quality EEFF",
        data={**DIRECT_DATA, CONF_ADOPTED: False, CONF_FIRMWARE_VERSION: "1.0.11"},
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    calls = _adopt_calls(mock_sensor_api)
    assert len(calls) == 1
    assert calls[0][2] == {
        "username": "ubnt",
        "password": "ubnt",
        "protocol": "wss",
        "hosts": [f"{HA_HOST}:7442"],
        "token": TOKEN,
    }
    assert entry.data[CONF_FIRMWARE_VERSION] == "1.0.12"

    ws = await _connect(hass, sensor_ws)
    await _wait(hass, lambda: entry.data[CONF_ADOPTED] is True)
    # x-ip in the fixture is the sensor's address; unchanged here.
    assert entry.data[CONF_HOST] == SENSOR_HOST
    await ws.close()

    moved = dict(HEADERS, **{"x-ip": "192.168.1.77"})
    port = hass.data[DATA_SERVER].server.port
    ws = await sensor_ws.ws_connect(
        f"wss://127.0.0.1:{port}/", protocols=("ucp4",), headers=moved, ssl=False
    )
    await _wait(hass, lambda: entry.data[CONF_HOST] == "192.168.1.77")
    await ws.close()
    await hass.config_entries.async_unload(entry.entry_id)


SOURCE_IP = (
    "custom_components.unifi_air_quality.direct_coordinator.network.async_get_source_ip"
)


async def _check(hass: HomeAssistant, freezer: FrozenDateTimeFactory, after) -> None:
    freezer.tick(after)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_missing_sensor_gets_repair_issue_not_readopted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_sensor_api: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
    sensor_ws: aiohttp.ClientSession,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A sensor that stays away may be moving to Protect: ask, don't adopt."""
    issue_id = f"not_connected_{direct_entry.entry_id}"
    direct_entry.add_to_hass(hass)
    with patch(SOURCE_IP, return_value=HA_HOST):
        await hass.config_entries.async_setup(direct_entry.entry_id)
        await _check(hass, freezer, NOT_CONNECTED_GRACE_PERIOD)
        await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert _adopt_calls(mock_sensor_api) == []
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_key == "sensor_not_connected"
    assert issue.translation_placeholders == {
        "name": "UP Air Quality EEFF",
        CONF_HOST: SENSOR_HOST,
    }

    # Connecting clears it.
    ws = await _connect(hass, sensor_ws)
    await _wait(hass, lambda: issue_registry.async_get_issue(DOMAIN, issue_id) is None)
    await ws.close()

    # A short absence (a reboot) doesn't raise it again.
    await _wait(hass, lambda: not direct_entry.runtime_data.data[MAC].is_connected)
    with patch(SOURCE_IP, return_value=HA_HOST):
        await _check(hass, freezer, timedelta(seconds=10))
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # Still away at the next check: raised again. Unloading removes it.
    with patch(SOURCE_IP, return_value=HA_HOST):
        await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    await hass.config_entries.async_unload(direct_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_readopt_when_home_assistant_ip_changed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A new Home Assistant address is given to the sensor, if it is ours."""
    aioclient_mock.post(INFO_URL, json=INFO)
    aioclient_mock.post(ADOPT_URL, json={})
    direct_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(direct_entry.entry_id)

    with patch(SOURCE_IP, return_value="192.168.1.11"):
        await _check(hass, freezer, NOT_CONNECTED_GRACE_PERIOD)
    calls = _adopt_calls(aioclient_mock)
    assert len(calls) == 1
    assert calls[0][2]["hosts"] == ["192.168.1.11:7442"]
    assert direct_entry.data[CONF_CONSOLE_HOST] == "192.168.1.11"
    assert (
        issue_registry.async_get_issue(DOMAIN, f"not_connected_{direct_entry.entry_id}")
        is None
    )

    # Another device now has the sensor's address: leave it alone.
    aioclient_mock.clear_requests()
    aioclient_mock.post(INFO_URL, json={**INFO, "mac": "001122334455"})
    aioclient_mock.post(ADOPT_URL, json={})
    with patch(SOURCE_IP, return_value="192.168.1.12"):
        await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert _adopt_calls(aioclient_mock) == []
    assert "is 001122334455, not sensor AABBCCDDEEFF" in caplog.text
    assert issue_registry.async_get_issue(
        DOMAIN, f"not_connected_{direct_entry.entry_id}"
    )

    # Taken by Protect (login changed): warn once, never take it.
    caplog.clear()
    aioclient_mock.clear_requests()
    aioclient_mock.post(INFO_URL, status=401)
    with caplog.at_level(logging.WARNING):
        for ip in ("192.168.1.13", "192.168.1.14"):
            with patch(SOURCE_IP, return_value=ip):
                await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert caplog.text.count("rejected the login") == 1

    # Source IP lookup failing keeps the stored address.
    with patch(SOURCE_IP, side_effect=OSError):
        await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert direct_entry.data[CONF_CONSOLE_HOST] == "192.168.1.14"

    await hass.config_entries.async_unload(direct_entry.entry_id)


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_typed_address_is_kept(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A typed-in address, such as a Docker host's, is never replaced."""
    aioclient_mock.post(INFO_URL, json=INFO)
    aioclient_mock.post(ADOPT_URL, json={})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="UP Air Quality EEFF",
        data={**DIRECT_DATA, CONF_FOLLOW_SOURCE_IP: False},
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)

    with patch(SOURCE_IP, return_value="172.17.0.2"):
        await _check(hass, freezer, NOT_CONNECTED_GRACE_PERIOD)
        await _check(hass, freezer, CONNECTION_CHECK_INTERVAL)
    assert _adopt_calls(aioclient_mock) == []
    assert entry.data[CONF_CONSOLE_HOST] == HA_HOST
    assert issue_registry.async_get_issue(DOMAIN, f"not_connected_{entry.entry_id}")

    # Adopting again uses the typed-in address too.
    with patch(SOURCE_IP, return_value="172.17.0.2"):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: READOPT}, blocking=True
        )
    calls = _adopt_calls(aioclient_mock)
    assert len(calls) == 1
    assert calls[0][2]["hosts"] == [f"{HA_HOST}:7442"]
    assert entry.data[CONF_CONSOLE_HOST] == HA_HOST

    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_repair_flow_readopts(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
) -> None:
    """The repair's fix button adopts the sensor, showing errors."""
    aioclient_mock.post(INFO_URL, status=401)
    direct_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(direct_entry.entry_id)
    with patch(SOURCE_IP, return_value=HA_HOST):
        await _check(hass, freezer, NOT_CONNECTED_GRACE_PERIOD)
    issue_id = f"not_connected_{direct_entry.entry_id}"

    flow = await async_create_fix_flow(
        hass, issue_id, {"entry_id": direct_entry.entry_id}
    )
    flow.hass = hass
    flow.handler = DOMAIN
    flow.issue_id = issue_id
    result = await flow.async_step_init()
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"][CONF_HOST] == SENSOR_HOST

    result = await flow.async_step_confirm({})
    assert result["errors"] == {"base": "sensor_invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(INFO_URL, json=INFO)
    aioclient_mock.post(ADOPT_URL, json={})
    result = await flow.async_step_confirm({})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(_adopt_calls(aioclient_mock)) == 1

    await hass.config_entries.async_unload(direct_entry.entry_id)
    result = await flow.async_step_confirm({})
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.usefixtures("socket_enabled", "free_port", "mock_sensor_api")
async def test_entries_share_one_listener(
    hass: HomeAssistant, direct_entry: MockConfigEntry
) -> None:
    """Two sensors use the same listener; it stops with the last entry."""
    other = MockConfigEntry(
        domain=DOMAIN,
        data={**DIRECT_DATA, CONF_MAC: "112233445566", CONF_HOST: "192.168.1.51"},
        unique_id="11:22:33:44:55:66",
    )
    direct_entry.add_to_hass(hass)
    other.add_to_hass(hass)
    # Setting up the integration loads both entries.
    await hass.config_entries.async_setup(direct_entry.entry_id)
    await hass.async_block_till_done()
    assert other.state is ConfigEntryState.LOADED
    shared = hass.data[DATA_SERVER]
    assert shared.users == 2

    await hass.config_entries.async_unload(direct_entry.entry_id)
    assert hass.data[DATA_SERVER] is shared
    assert shared.users == 1
    await hass.config_entries.async_unload(other.entry_id)
    assert DATA_SERVER not in hass.data


@pytest.mark.usefixtures("mock_sensor_api")
async def test_listener_port_in_use_retries(
    hass: HomeAssistant, direct_entry: MockConfigEntry
) -> None:
    """If the port can't be bound, setup is retried later."""
    with patch(
        "custom_components.unifi_air_quality.direct.server.ConsoleServer.start",
        side_effect=OSError("address in use"),
    ):
        direct_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(direct_entry.entry_id)
    assert direct_entry.state is ConfigEntryState.SETUP_RETRY
    assert DATA_SERVER not in hass.data


# --------------------------------------------------------------------------
# Settings and actions
# --------------------------------------------------------------------------

BRIGHTNESS = "number.up_air_quality_eeff_ring_led_brightness"
READOPT = "button.up_air_quality_eeff_adopt_again"


async def _answer_set_config(ws: aiohttp.ClientWebSocketResponse) -> dict:
    """Play the sensor: answer a setConfig as firmware 1.0.19 does."""
    request = decode_message(await ws.receive_bytes(timeout=5))
    assert request.action == "setConfig"
    head = {
        "timestamp": 1,
        "id": request.id,
        "type": "response",
        "errorCode": -61,
        "error": " [195]",
    }
    await ws.send_bytes(encode_message(head, {}))
    return request.body


@pytest.mark.usefixtures("socket_enabled", "free_port", "mock_sensor_api")
async def test_ring_led_brightness(
    hass: HomeAssistant,
    direct_entry: MockConfigEntry,
    sensor_ws: aiohttp.ClientSession,
) -> None:
    """The slider sends setConfig, and the value is sent again on reconnect."""
    direct_entry.add_to_hass(hass)
    with patch.object(direct_coordinator, "SETTINGS_DELAY", 0):
        await hass.config_entries.async_setup(direct_entry.entry_id)
        assert hass.states.get(BRIGHTNESS).state == STATE_UNAVAILABLE
        coordinator = direct_entry.runtime_data
        with pytest.raises(HomeAssistantError) as err:
            await coordinator.async_set_ring_led_brightness(10)
        assert err.value.translation_key == "sensor_not_connected"

        ws = await _connect(hass, sensor_ws)
        await _wait(hass, lambda: hass.states.get(BRIGHTNESS).state == STATE_UNKNOWN)
        state = hass.states.get(BRIGHTNESS)
        assert state.attributes["min"] == 0
        assert state.attributes["max"] == 100
        assert state.attributes["mode"] == "slider"

        call = hass.async_create_task(
            hass.services.async_call(
                "number",
                "set_value",
                {ATTR_ENTITY_ID: BRIGHTNESS, "value": 10},
                blocking=True,
            )
        )
        # Answered with an error code but applied, as on real hardware.
        assert await _answer_set_config(ws) == {"ringLedBrightness": 10}
        await call
        assert hass.states.get(BRIGHTNESS).state == "10"
        assert direct_entry.data[CONF_RING_LED_BRIGHTNESS] == 10
        await ws.close()

        # A reconnecting sensor gets the brightness kept in Home Assistant.
        ws = await _connect(hass, sensor_ws)
        assert await _answer_set_config(ws) == {"ringLedBrightness": 10}
        await ws.close()
    await hass.config_entries.async_unload(direct_entry.entry_id)


@pytest.mark.usefixtures("socket_enabled", "free_port")
async def test_readopt_button(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    direct_entry: MockConfigEntry,
) -> None:
    """The button adopts the sensor again and reports failures."""
    aioclient_mock.post(INFO_URL, json=INFO)
    aioclient_mock.post(ADOPT_URL, json={})
    direct_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(direct_entry.entry_id)
    # Usable while the sensor is away, which is when it is needed.
    assert hass.states.get(READOPT).state == STATE_UNKNOWN

    with patch(SOURCE_IP, return_value=HA_HOST):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: READOPT}, blocking=True
        )
    calls = _adopt_calls(aioclient_mock)
    assert len(calls) == 1
    assert calls[0][2]["hosts"] == [f"{HA_HOST}:7442"]

    aioclient_mock.clear_requests()
    aioclient_mock.post(INFO_URL, status=401)
    with (
        patch(SOURCE_IP, return_value=HA_HOST),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: READOPT}, blocking=True
        )
    assert err.value.translation_key == "readopt_sensor_invalid_auth"
    assert _adopt_calls(aioclient_mock) == []
    await hass.config_entries.async_unload(direct_entry.entry_id)
