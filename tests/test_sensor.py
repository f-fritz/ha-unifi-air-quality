"""Tests for the UniFi Protect Air Quality sensor platform."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.unifi_air_quality.const import DOMAIN

from .conftest import LOGIN_URL, SENSORS_URL

EXPECTED_STATES = {
    "sensor.up_air_quality_air_quality_index": ("2", None),
    "sensor.up_air_quality_carbon_dioxide": ("624", "ppm"),
    "sensor.up_air_quality_pm1": ("0.3", "μg/m³"),
    "sensor.up_air_quality_pm2_5": ("0.4", "μg/m³"),
    "sensor.up_air_quality_pm4": ("0.4", "μg/m³"),
    "sensor.up_air_quality_pm10": ("0.5", "μg/m³"),
    "sensor.up_air_quality_temperature": ("23.02", "°C"),
    "sensor.up_air_quality_humidity": ("46.02", "%"),
    "sensor.up_air_quality_voc_index": ("102", None),
    "sensor.up_air_quality_nox_index": ("1", None),
    "sensor.up_air_quality_tvoc": ("5.8", None),
    "sensor.up_air_quality_vape": ("0", None),
}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_console")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all air quality metrics become sensors with values and units."""
    await _setup(hass, config_entry)

    entities = er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert {e.entity_id for e in entities} == set(EXPECTED_STATES)
    for entity_id, (value, unit) in EXPECTED_STATES.items():
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.state == value, entity_id
        assert state.attributes.get("unit_of_measurement") == unit, entity_id
    assert hass.states.get("sensor.up_air_quality_vape").attributes["status"] == "safe"
    assert (
        entity_registry.async_get("sensor.up_air_quality_carbon_dioxide").unique_id
        == "aa:bb:cc:dd:ee:ff_co2"
    )


@pytest.mark.usefixtures("mock_console")
async def test_device_separate_from_protect_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test entities get an own device even when unifiprotect has the same MAC."""
    protect_entry = MockConfigEntry(domain="unifiprotect")
    protect_entry.add_to_hass(hass)
    protect_device = device_registry.async_get_or_create(
        config_entry_id=protect_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "AABBCCDDEEFF")},
        name="UP Air Quality",
    )

    await _setup(hass, config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "aa:bb:cc:dd:ee:ff"), config_entry.entry_id
    )
    assert device is not None
    assert device.id != protect_device.id
    assert device.config_entry_id == config_entry.entry_id
    assert device.model == "UP-AirQuality"
    assert device.sw_version == "1.0.16"


async def test_disabled_and_missing_metrics_skipped(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list[dict[str, Any]],
    config_entry: MockConfigEntry,
) -> None:
    """Test metrics disabled in Protect or absent from the payload get no entity."""
    sensor = sensors_payload[0]
    sensor["airQualitySettings"]["co2Settings"]["isEnabled"] = False
    del sensor["airQuality"]["nox"]
    sensors_payload.append({"id": "2", "mac": "001122334455", "type": "UFP-SENSE"})
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)

    await _setup(hass, config_entry)

    assert hass.states.get("sensor.up_air_quality_carbon_dioxide") is None
    assert hass.states.get("sensor.up_air_quality_nox_index") is None
    assert hass.states.get("sensor.up_air_quality_pm2_5") is not None
    assert len(hass.states.async_all("sensor")) == len(EXPECTED_STATES) - 2


async def test_unavailable_when_disconnected_and_new_metric_added(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list[dict[str, Any]],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test disconnect makes entities unavailable and late metrics get added."""
    del sensors_payload[0]["airQuality"]["nox"]
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    await _setup(hass, config_entry)
    assert hass.states.get("sensor.up_air_quality_nox_index") is None

    updated = [dict(sensors_payload[0])]
    updated[0]["state"] = "DISCONNECTED"
    updated[0]["airQuality"] = {
        **sensors_payload[0]["airQuality"],
        "nox": {"value": 3, "status": "neutral"},
    }
    aioclient_mock.clear_requests()
    aioclient_mock.get(SENSORS_URL, json=updated)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.up_air_quality_carbon_dioxide").state
        == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.up_air_quality_nox_index").state == (
        STATE_UNAVAILABLE
    )

    updated[0]["state"] = "CONNECTED"
    aioclient_mock.clear_requests()
    aioclient_mock.get(SENSORS_URL, json=updated)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.up_air_quality_nox_index").state == "3"


async def test_sensor_removed_from_console(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sensors_payload: list[dict[str, Any]],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities become unavailable when the sensor disappears."""
    aioclient_mock.post(LOGIN_URL, json={})
    aioclient_mock.get(SENSORS_URL, json=sensors_payload)
    await _setup(hass, config_entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(SENSORS_URL, json=[])
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.up_air_quality_pm2_5")
    assert state.state == STATE_UNAVAILABLE
    assert "status" not in state.attributes
