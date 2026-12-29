"""Base entity for the Smobot integration."""

from __future__ import annotations

from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import SmobotDataUpdateCoordinator


class SmobotEntity(CoordinatorEntity[SmobotDataUpdateCoordinator]):
    """Base class for all Smobot entities. One entry = one device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SmobotDataUpdateCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
            name="Smobot",
            manufacturer=MANUFACTURER,
            model=MODEL,
            configuration_url=f"http://{coordinator.config_entry.data[CONF_HOST]}/",
        )
