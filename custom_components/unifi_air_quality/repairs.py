"""Repairs for the UniFi Protect Air Quality integration."""

from __future__ import annotations

from typing import Any

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
import voluptuous as vol

from .direct_coordinator import DirectCoordinator


class ReadoptFlow(RepairsFlow):
    """Adopt a sensor that is not connected to Home Assistant again."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Start the flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Re-adopt after confirmation."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self.hass.config_entries.async_get_entry(self._entry_id)
            coordinator = getattr(entry, "runtime_data", None)
            if not isinstance(coordinator, DirectCoordinator):
                return self.async_abort(reason="entry_not_loaded")
            if (error := await coordinator.async_adopt()) is None:
                return self.async_create_entry(data={})
            errors["base"] = error
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders=self.issue_placeholders,
        )

    @property
    def issue_placeholders(self) -> dict[str, str]:
        """Return the issue's placeholders for the form."""
        issue = ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id)
        return dict(issue.translation_placeholders or {}) if issue else {}


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the fix flow for an issue."""
    return ReadoptFlow(str((data or {})["entry_id"]))
