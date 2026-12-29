"""Binary sensor platform for the Smobot integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)

from .entity import SmobotEntity

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback
    from pysmobot import SmobotStatus

    from .coordinator import SmobotDataUpdateCoordinator
    from .data import SmobotConfigEntry


@dataclass(frozen=True, kw_only=True)
class SmobotBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a Smobot binary sensor."""

    is_on_fn: Callable[[SmobotStatus], bool | None]


BINARY_SENSOR_DESCRIPTIONS: tuple[SmobotBinarySensorEntityDescription, ...] = (
    SmobotBinarySensorEntityDescription(
        key="controlling",
        name="Controlling",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=lambda status: status.controlling,
    ),
    SmobotBinarySensorEntityDescription(
        key="damper_fault",
        name="Damper fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda status: status.damper_fault,
    ),
    SmobotBinarySensorEntityDescription(
        key="pit_probe_problem",
        name="Pit probe problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda status: status.grill_f is None,
    ),
    SmobotBinarySensorEntityDescription(
        key="lid_open_device_flag",
        name="Lid open (device flag)",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_registry_enabled_default=False,
        # Disabled by default and named "(device flag)" on purpose - ld has missed
        # real openings outright and has stuck on for 8.5+ hours with the lid closed.
        # Not a substitute for a real lid sensor.
        is_on_fn=lambda status: status.lid_open,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - required by the platform signature
    entry: SmobotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Smobot binary sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        [
            SmobotConnectedBinarySensor(coordinator),
            *(
                SmobotBinarySensor(coordinator, description)
                for description in BINARY_SENSOR_DESCRIPTIONS
            ),
        ],
    )


class SmobotBinarySensor(SmobotEntity, BinarySensorEntity):
    """A Smobot condition derived from the latest status."""

    entity_description: SmobotBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: SmobotDataUpdateCoordinator,
        description: SmobotBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return true if the condition is active."""
        return self.entity_description.is_on_fn(self.coordinator.data)


class SmobotConnectedBinarySensor(SmobotEntity, BinarySensorEntity):
    """
    Whether the Smobot has answered a poll within the offline window.

    Unlike every other entity here, this one stays available even once the
    coordinator itself gives up - reporting "unavailable" instead of "off" would
    defeat the purpose of a connectivity sensor.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_name = "Connected"

    def __init__(self, coordinator: SmobotDataUpdateCoordinator) -> None:
        """Initialize the connected binary sensor."""
        super().__init__(coordinator, "connected")

    @property
    def available(self) -> bool:
        """Always available - it's what reports whether the device is reachable."""
        return True

    @property
    def is_on(self) -> bool:
        """Return true if the last poll succeeded within the offline window."""
        return self.coordinator.last_update_success
