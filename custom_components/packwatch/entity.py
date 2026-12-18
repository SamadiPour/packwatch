"""Base entity for packwatch."""

from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PackwatchCoordinator


class PackwatchEntity(CoordinatorEntity[PackwatchCoordinator]):
    """An entity of one BMS. Read-only: no entity of this integration ever writes to a BMS."""

    _attr_has_entity_name = True
    needs_snapshot = True  # unavailable until the first reading

    def __init__(self, coordinator: PackwatchCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device_key}_{key}"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return not self.needs_snapshot or self.coordinator.data.snapshot is not None
