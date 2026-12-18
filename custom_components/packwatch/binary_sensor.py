"""Binary sensors for packwatch: switches, balancing, protection, alarms, link."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant

from packwatch.model import Snapshot

from .coordinator import PackwatchConfigEntry, PackwatchCoordinator
from .entity import PackwatchEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class PackwatchBinarySensorEntityDescription(BinarySensorEntityDescription):
    """A packwatch binary sensor, computed from the latest reading."""

    is_on_fn: Callable[[Snapshot], bool | None]
    attr_fn: Callable[[Snapshot], dict[str, Any] | None] | None = None


def in_list(extra_key: str, name: str) -> Callable[[Snapshot], bool | None]:
    """Whether `name` is in a list the UP status block reports (None if the board does not report it)."""

    def is_on(s: Snapshot) -> bool | None:
        values = s.extra.get(extra_key)
        return None if values is None else name in values

    return is_on


BINARY_SENSORS: tuple[PackwatchBinarySensorEntityDescription, ...] = (
    PackwatchBinarySensorEntityDescription(
        key="charge_switch", translation_key="charge_switch", is_on_fn=lambda s: s.charge_fet
    ),
    PackwatchBinarySensorEntityDescription(
        key="discharge_switch", translation_key="discharge_switch", is_on_fn=lambda s: s.discharge_fet
    ),
    PackwatchBinarySensorEntityDescription(
        key="balancing",
        translation_key="balancing",
        is_on_fn=lambda s: None if s.source == "summary" else bool(s.balancing),  # not in the summary
        attr_fn=lambda s: {"cells": list(s.balancing)},
    ),
    PackwatchBinarySensorEntityDescription(
        key="protection",
        translation_key="protection",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: bool(s.faults),
        attr_fn=lambda s: {"active": list(s.faults)},
    ),
    PackwatchBinarySensorEntityDescription(
        key="alarm",
        translation_key="alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: None if s.source == "summary" else bool(s.alarms),
        attr_fn=lambda s: {"active": list(s.alarms)},
    ),
    PackwatchBinarySensorEntityDescription(
        key="heater",
        translation_key="heater",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_registry_enabled_default=False,
        is_on_fn=in_list("switches", "heater"),
    ),
    PackwatchBinarySensorEntityDescription(
        key="current_limiting",
        translation_key="current_limiting",
        entity_registry_enabled_default=False,
        is_on_fn=in_list("switches", "current limiting"),
    ),
    PackwatchBinarySensorEntityDescription(
        key="charger_detected",
        translation_key="charger_detected",
        device_class=BinarySensorDeviceClass.PLUG,
        entity_registry_enabled_default=False,
        is_on_fn=in_list("external", "charger"),
    ),
    PackwatchBinarySensorEntityDescription(
        key="load_detected",
        translation_key="load_detected",
        device_class=BinarySensorDeviceClass.PLUG,
        entity_registry_enabled_default=False,
        is_on_fn=in_list("external", "load"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: PackwatchConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [PackwatchBinarySensor(coordinator, d) for d in BINARY_SENSORS]
    entities.append(PackwatchConnectivitySensor(coordinator))
    async_add_entities(entities)


class PackwatchBinarySensor(PackwatchEntity, BinarySensorEntity):
    """A state read from the BMS."""

    entity_description: PackwatchBinarySensorEntityDescription

    def __init__(self, coordinator: PackwatchCoordinator, description: PackwatchBinarySensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        s = self.coordinator.data.snapshot
        return self.entity_description.is_on_fn(s) if s is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        s = self.coordinator.data.snapshot
        fn = self.entity_description.attr_fn
        return fn(s) if fn and s is not None else None


class PackwatchConnectivitySensor(PackwatchEntity, BinarySensorEntity):
    """Whether packwatch is connected to the BMS (or its Wi-Fi module). Always available."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "connected"
    needs_snapshot = False

    def __init__(self, coordinator: PackwatchCoordinator) -> None:
        super().__init__(coordinator, "connected")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.is_connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator  # request and timeout counts change every read: see the diagnostics
        attrs: dict[str, Any] = {
            "transport": c.link.kind,
            "protocol": c.driver.protocol,
            "capabilities": sorted(c.driver.capabilities),
        }
        if c.data.info.module_firmware:
            attrs["module_firmware"] = c.data.info.module_firmware
        if not c.last_update_success and c.last_exception is not None:
            attrs["last_error"] = str(c.last_exception)
        return attrs
