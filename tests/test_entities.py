"""Smoke tests for the Smobot sensor, binary_sensor, and number entities."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import make_status

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

DAMPER_ENTITY = "sensor.smobot_damper_output"
PIT_PROBE_PROBLEM_ENTITY = "binary_sensor.smobot_pit_probe_problem"
LID_FLAG_ENTITY = "binary_sensor.smobot_lid_open_device_flag"
SETPOINT_ENTITY = "number.smobot_set_point"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_damper_output_unknown_when_not_controlling(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """In manual mode `dpr` holds a stale value - the sensor should say unknown."""
    mock_smobot_client.get_status.return_value = make_status(ds=0, dpr=22)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(DAMPER_ENTITY).state == "unknown"


async def test_damper_output_reports_when_controlling(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """When the controller is driving the damper, its output is a real percentage."""
    mock_smobot_client.get_status.return_value = make_status(ds=1, dpr=47)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(DAMPER_ENTITY).state == "47"


async def test_pit_probe_problem_on_when_grill_reading_lost(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Grl == 999 (probe unplugged) should trip the pit probe problem sensor."""
    mock_smobot_client.get_status.return_value = make_status(grl=999)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(PIT_PROBE_PROBLEM_ENTITY).state == "on"


async def test_lid_open_device_flag_disabled_by_default(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The unreliable device lid flag must not be enabled out of the box."""
    await _setup(hass, mock_config_entry)

    entity_registry = er.async_get(hass)
    entry = entity_registry.async_get(LID_FLAG_ENTITY)
    assert entry is not None
    assert entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(LID_FLAG_ENTITY) is None


async def test_setpoint_number_initial_value(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The number entity reports the device's current set point."""
    mock_smobot_client.get_status.return_value = make_status(set=225)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(SETPOINT_ENTITY).state == "225"


async def test_setpoint_write_confirmed_by_readback(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Writing a new set point reads it back and only then updates the entity."""
    mock_smobot_client.get_status.side_effect = [
        make_status(set=225),  # coordinator's first refresh
        make_status(set=250),  # read-back after the write
    ]
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": SETPOINT_ENTITY, "value": 250},
        blocking=True,
    )

    mock_smobot_client.set_setpoint.assert_awaited_once_with(250, min_f=150, max_f=600)
    assert hass.states.get(SETPOINT_ENTITY).state == "250"


async def test_setpoint_write_not_confirmed_raises(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the device never reports the new set point, the write surfaces an error."""
    monkeypatch.setattr(
        "custom_components.smobot.number.SETPOINT_CONFIRM_TIMEOUT",
        -1,
    )
    mock_smobot_client.get_status.return_value = make_status(set=225)
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": SETPOINT_ENTITY, "value": 250},
            blocking=True,
        )

    mock_smobot_client.set_setpoint.assert_awaited_once_with(250, min_f=150, max_f=600)
    assert hass.states.get(SETPOINT_ENTITY).state == "225"
