"""Custom types for the Smobot integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from pysmobot import SmobotClient

    from .coordinator import SmobotDataUpdateCoordinator


type SmobotConfigEntry = ConfigEntry[SmobotRuntimeData]


@dataclass
class SmobotRuntimeData:
    """Runtime data for a configured Smobot."""

    client: SmobotClient
    coordinator: SmobotDataUpdateCoordinator
