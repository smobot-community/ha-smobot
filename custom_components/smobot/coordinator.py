"""DataUpdateCoordinator for the Smobot integration."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from pysmobot import SmobotConnectionError, SmobotResponseError

from .const import DIAGNOSTICS_RAW_HISTORY, DOMAIN, LOGGER

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pysmobot import SmobotClient, SmobotStatus

    from .data import SmobotConfigEntry


class SmobotDataUpdateCoordinator(DataUpdateCoordinator["SmobotStatus"]):
    """
    Polls the Smobot and tolerates isolated poll failures.

    A single bad poll never makes entities unavailable - the device's own web server
    resets a connection if something else (its own web UI, a second poller) talks to it
    at the same time (notes/api.md), and that recovers on the next poll. `UpdateFailed`
    is only raised once `offline_window` has passed since the last successful poll,
    which is what actually drives the "Connected" binary sensor and entity availability.
    """

    config_entry: SmobotConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        client: SmobotClient,
        poll_interval: int,
        offline_window: int,
        config_entry: SmobotConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass=hass,
            logger=LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=poll_interval),
            config_entry=config_entry,
        )
        self.client = client
        self.offline_window = offline_window
        # Serializes every request to the device (polls and set point writes) - the
        # device's web server resets concurrent connections (notes/api.md).
        self.lock = asyncio.Lock()
        self.raw_history: deque[dict[str, Any]] = deque(maxlen=DIAGNOSTICS_RAW_HISTORY)
        self._last_success = dt_util.utcnow()

    async def _async_update_data(self) -> SmobotStatus:
        """Poll the device, tolerating failures within the offline window."""
        try:
            async with self.lock:
                status = await self.client.get_status()
        except (SmobotConnectionError, SmobotResponseError) as err:
            if self.data is None:
                # Never had a good reading - nothing to fall back on.
                raise UpdateFailed(str(err)) from err
            since_success = dt_util.utcnow() - self._last_success
            if since_success >= timedelta(seconds=self.offline_window):
                elapsed = since_success.total_seconds()
                msg = f"No successful poll in {elapsed:.0f}s: {err}"
                raise UpdateFailed(msg) from err
            LOGGER.debug(
                "Poll failed (within offline window, keeping last data): %s", err
            )
            return self.data

        self._last_success = dt_util.utcnow()
        self.raw_history.append(status.raw)
        return status

    def async_set_confirmed_status(self, status: SmobotStatus) -> None:
        """
        Record a status read outside the normal poll loop (e.g. after a write).

        Keeps the offline-window bookkeeping and raw history consistent with a
        regular poll, so a successful set point read-back also counts as contact.
        """
        self._last_success = dt_util.utcnow()
        self.raw_history.append(status.raw)
        self.async_set_updated_data(status)
