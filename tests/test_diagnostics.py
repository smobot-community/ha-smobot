"""Tests for the Smobot diagnostics download."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.diagnostics import REDACTED

from custom_components.smobot.diagnostics import async_get_config_entry_diagnostics

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

# Matches conftest.py's _BASE_PAYLOAD, which mock_smobot_client reports by default.
_DEFAULT_SETPOINT_F = 225


async def test_diagnostics_redacts_host_and_includes_raw_history(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Diagnostics should redact the host and surface recent raw payloads."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert diagnostics["entry_data"]["host"] == REDACTED
    assert len(diagnostics["raw_history"]) == 1
    assert diagnostics["raw_history"][0]["set"] == _DEFAULT_SETPOINT_F
    assert diagnostics["last_update_success"] is True
