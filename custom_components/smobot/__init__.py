"""
The Smobot integration.

Monitors a Smobot kamado smoker controller over its local, unauthenticated LAN API.
Never sits in the control path: the controller's own PID loop stays in charge, and the
only write this integration can send is a clamped set point (see the "Set point" number
entity), never sent automatically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.const import CONF_HOST, Platform
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pysmobot import SmobotClient

from .const import (
    CONF_OFFLINE_WINDOW,
    CONF_POLL_INTERVAL,
    DEFAULT_OFFLINE_WINDOW,
    DEFAULT_POLL_INTERVAL,
)
from .coordinator import SmobotDataUpdateCoordinator
from .data import SmobotRuntimeData

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .data import SmobotConfigEntry

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER]


async def async_setup_entry(hass: HomeAssistant, entry: SmobotConfigEntry) -> bool:
    """Set up Smobot from a config entry."""
    client = SmobotClient(entry.data[CONF_HOST], session=async_get_clientsession(hass))
    coordinator = SmobotDataUpdateCoordinator(
        hass,
        client=client,
        poll_interval=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        offline_window=entry.options.get(CONF_OFFLINE_WINDOW, DEFAULT_OFFLINE_WINDOW),
        config_entry=entry,
    )
    entry.runtime_data = SmobotRuntimeData(client=client, coordinator=coordinator)

    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: SmobotConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: SmobotConfigEntry) -> None:
    """Reload the entry when options (poll interval, offline window) change."""
    await hass.config_entries.async_reload(entry.entry_id)
