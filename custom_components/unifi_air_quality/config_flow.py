"""Config flow for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.helpers.device_registry import format_mac
import voluptuous as vol

from . import create_client
from .api import AirQualitySensor, CannotConnect, InvalidAuth
from .const import DEFAULT_VERIFY_SSL, DOMAIN, LOGGER

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class UnifiAirQualityConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for UniFi Protect Air Quality."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            sensors, error = await self._async_fetch(user_input)
            if error:
                errors["base"] = error
            elif not sensors:
                return self.async_abort(reason="no_devices_found")
            else:
                await self.async_set_unique_id(_unique_id(user_input, sensors))
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                return self.async_create_entry(
                    title=user_input[CONF_HOST], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a reauthentication request."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, **user_input}
            _, error = await self._async_fetch(data)
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_USERNAME: entry.data[CONF_USERNAME]}
            ),
            description_placeholders={CONF_HOST: entry.data[CONF_HOST]},
            errors=errors,
        )

    async def _async_fetch(
        self, data: dict[str, Any]
    ) -> tuple[dict[str, AirQualitySensor], str | None]:
        client = create_client(self.hass, data)
        try:
            return await client.get_air_quality_sensors(), None
        except InvalidAuth:
            return {}, "invalid_auth"
        except CannotConnect:
            return {}, "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error")
            return {}, "unknown"


def _unique_id(data: dict[str, Any], sensors: dict[str, AirQualitySensor]) -> str:
    for sensor in sensors.values():
        if sensor.nvr_mac:
            return format_mac(sensor.nvr_mac)
    return str(data[CONF_HOST])
