"""Sensor platform for the Smobot integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature

from .entity import SmobotEntity

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback
    from pysmobot import SmobotStatus

    from .coordinator import SmobotDataUpdateCoordinator
    from .data import SmobotConfigEntry


@dataclass(frozen=True, kw_only=True)
class SmobotSensorEntityDescription(SensorEntityDescription):
    """Describes a Smobot sensor."""

    value_fn: Callable[[SmobotStatus], int | None]


def _diagnostic_raw(key: str) -> Callable[[SmobotStatus], int | None]:
    """Pull an undecoded int straight out of the raw payload, by its device key."""
    return lambda status: status.raw.get(key)


SENSOR_DESCRIPTIONS: tuple[SmobotSensorEntityDescription, ...] = (
    SmobotSensorEntityDescription(
        key="grill_temperature",
        name="Grill temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        value_fn=lambda status: status.grill_f,
    ),
    SmobotSensorEntityDescription(
        key="food_probe_1",
        name="Food probe 1",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        value_fn=lambda status: status.food1_f,
    ),
    SmobotSensorEntityDescription(
        key="food_probe_2",
        name="Food probe 2",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        value_fn=lambda status: status.food2_f,
    ),
    SmobotSensorEntityDescription(
        key="damper_output",
        name="Damper output",
        icon="mdi:valve",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        # Unknown whenever the controller isn't driving the damper itself - e.g. in
        # manual mode `dpr` keeps showing the stale last-auto value (notes/api.md).
        value_fn=lambda status: status.damper_pct if status.controlling else None,
    ),
    # Diagnostic, disabled by default: raw values kept for troubleshooting only.
    SmobotSensorEntityDescription(
        key="pid_error",
        name="PID error",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.pid_error,
    ),
    SmobotSensorEntityDescription(
        key="pid_p",
        name="PID P term",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.pid_p,
    ),
    SmobotSensorEntityDescription(
        key="pid_i",
        name="PID I term",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.pid_i,
    ),
    SmobotSensorEntityDescription(
        key="pid_d",
        name="PID D term",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.pid_d,
    ),
    SmobotSensorEntityDescription(
        key="kp",
        name="PID gain Kp",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.kp,
    ),
    SmobotSensorEntityDescription(
        key="ki",
        name="PID gain Ki",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.ki,
    ),
    SmobotSensorEntityDescription(
        key="kd",
        name="PID gain Kd",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.kd,
    ),
    SmobotSensorEntityDescription(
        key="flg_raw",
        name="Status flags (raw)",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.flg,
    ),
    SmobotSensorEntityDescription(
        key="ds_raw",
        name="Controlling flag (raw)",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.ds,
    ),
    SmobotSensorEntityDescription(
        key="sot_raw",
        name="Set-point-reached flag (raw)",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.sot,
    ),
    SmobotSensorEntityDescription(
        key="ld_raw",
        name="Lid flag (raw)",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_diagnostic_raw("ld"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - required by the platform signature
    entry: SmobotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Smobot sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        SmobotSensor(coordinator, description) for description in SENSOR_DESCRIPTIONS
    )


class SmobotSensor(SmobotEntity, SensorEntity):
    """A single field from the Smobot's latest status."""

    entity_description: SmobotSensorEntityDescription

    def __init__(
        self,
        coordinator: SmobotDataUpdateCoordinator,
        description: SmobotSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | None:
        """Return the sensor's current value."""
        return self.entity_description.value_fn(self.coordinator.data)
