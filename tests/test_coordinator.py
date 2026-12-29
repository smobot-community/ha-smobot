"""
Tests for the Smobot coordinator's offline-window tolerance.

A single bad poll must never make entities unavailable - the device's own web server
resets connections if something else talks to it at the same time (notes/api.md in
the main repo), and that recovers on the next poll. Only once `offline_window` has
passed since the last successful poll should entities go unavailable, and even then
the "Connected" binary sensor must stay available and simply report "off".
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.const import STATE_UNAVAILABLE
from pysmobot import SmobotConnectionError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.smobot.const import DEFAULT_OFFLINE_WINDOW, DEFAULT_POLL_INTERVAL

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from homeassistant.core import HomeAssistant

GRILL_ENTITY = "sensor.smobot_grill_temperature"
CONNECTED_ENTITY = "binary_sensor.smobot_connected"


async def test_single_failed_poll_keeps_last_data(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer,
) -> None:
    """One bad poll does not make entities unavailable."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(GRILL_ENTITY).state == "200"

    mock_smobot_client.get_status.side_effect = SmobotConnectionError("blip")
    freezer.tick(timedelta(seconds=DEFAULT_POLL_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(GRILL_ENTITY).state == "200"
    assert hass.states.get(CONNECTED_ENTITY).state == "on"


async def test_offline_after_window(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer,
) -> None:
    """Past the offline window, entities go unavailable and Connected flips off."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_smobot_client.get_status.side_effect = SmobotConnectionError("still down")
    freezer.tick(timedelta(seconds=DEFAULT_OFFLINE_WINDOW + DEFAULT_POLL_INTERVAL * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(GRILL_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(CONNECTED_ENTITY).state == "off"


async def test_recovers_after_offline(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer,
) -> None:
    """A poll that succeeds again after the offline window brings entities back."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_smobot_client.get_status.side_effect = SmobotConnectionError("still down")
    freezer.tick(timedelta(seconds=DEFAULT_OFFLINE_WINDOW + DEFAULT_POLL_INTERVAL * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(CONNECTED_ENTITY).state == "off"

    mock_smobot_client.get_status.side_effect = None
    freezer.tick(timedelta(seconds=DEFAULT_POLL_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(GRILL_ENTITY).state == "200"
    assert hass.states.get(CONNECTED_ENTITY).state == "on"
