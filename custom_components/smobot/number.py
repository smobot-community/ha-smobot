"""Number platform for the Smobot integration."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pysmobot import SmobotConnectionError, SmobotResponseError

from .const import (
    MAX_SETPOINT_F,
    MIN_SETPOINT_F,
    SETPOINT_CONFIRM_TIMEOUT,
    SETPOINT_STEP_F,
)
from .entity import SmobotEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import SmobotDataUpdateCoordinator
    from .data import SmobotConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - required by the platform signature
    entry: SmobotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Smobot set point number entity."""
    async_add_entities([SmobotSetpointNumber(entry.runtime_data.coordinator)])


class SmobotSetpointNumber(SmobotEntity, NumberEntity):
    """
    The grill set point - the only write this integration ever sends.

    Always clamped to [MIN_SETPOINT_F, MAX_SETPOINT_F], both by the selector here and
    by `pysmobot.SmobotClient.set_setpoint` itself (CLAUDE.md rule 2). Never written
    except by a user, a service call, or a notification action wired to this entity -
    never automatically by an alarm.
    """

    _attr_name = "Set point"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_native_min_value = MIN_SETPOINT_F
    _attr_native_max_value = MAX_SETPOINT_F
    _attr_native_step = SETPOINT_STEP_F
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: SmobotDataUpdateCoordinator) -> None:
        """Initialize the set point number."""
        super().__init__(coordinator, "setpoint")

    @property
    def native_value(self) -> int | None:
        """Return the set point currently reported by the device."""
        return self.coordinator.data.setpoint_f

    async def async_set_native_value(self, value: float) -> None:
        """Write a new set point and wait for the device to confirm it."""
        target = int(value)
        client = self.coordinator.client
        try:
            async with self.coordinator.lock:
                await client.set_setpoint(
                    target, min_f=MIN_SETPOINT_F, max_f=MAX_SETPOINT_F
                )
                deadline = dt_util.utcnow() + timedelta(
                    seconds=SETPOINT_CONFIRM_TIMEOUT
                )
                while dt_util.utcnow() < deadline:
                    status = await client.get_status()
                    if status.setpoint_f == target:
                        self.coordinator.async_set_confirmed_status(status)
                        return
                    await asyncio.sleep(1)
        except (SmobotConnectionError, SmobotResponseError) as err:
            msg = f"Could not set the Smobot's set point to {target}°F: {err}"
            raise HomeAssistantError(msg) from err

        msg = (
            f"Smobot did not confirm set point {target}°F within "
            f"{SETPOINT_CONFIRM_TIMEOUT} s"
        )
        raise HomeAssistantError(msg)
