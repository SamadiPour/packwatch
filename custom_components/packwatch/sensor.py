"""Sensors for packwatch.

Fixed sensors come from a description table. One sensor per cell voltage and per temperature
sensor is added as soon as the BMS reports how many it has (cell voltages are the main reason to
log a BMS, so they are enabled; on a 16-cell pack that is 16 entities).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.typing import StateType

from packwatch.model import Snapshot, Status

from .const import CONN_BLE, CONN_WIFI_SERVER
from .coordinator import PackwatchConfigEntry, PackwatchCoordinator, PackwatchData
from .entity import PackwatchEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

PARALLEL_UPDATES = 0  # the coordinator does the reading
AMPERE_HOUR = "Ah"
MAX_STATE_LENGTH = 255
STATUS_OPTIONS = [str(Status.IDLE), str(Status.CHARGING), str(Status.DISCHARGING)]
CLOUD_STATES = ["stopped", "waiting", "resolving", "connecting", "connected", "disconnected", "error"]

Value = StateType | datetime


@dataclass(frozen=True, kw_only=True)
class PackwatchSensorEntityDescription(SensorEntityDescription):
    """A packwatch sensor: how to get its value (and attributes) from the coordinator data."""

    value_fn: Callable[[PackwatchData], Value]
    attr_fn: Callable[[PackwatchData], dict[str, Any] | None] | None = None
    exists_fn: Callable[[PackwatchCoordinator], bool] = lambda _c: True
    needs_snapshot: bool = True


def snap(fn: Callable[[Snapshot], Value]) -> Callable[[PackwatchData], Value]:
    """Value from the latest reading, None before the first one."""
    return lambda d: fn(d.snapshot) if d.snapshot is not None else None


def total(name: str) -> Callable[[PackwatchData], Value]:
    """Lifetime totals: from the reading, else from the last totals read."""

    def value(d: PackwatchData) -> Value:
        v = getattr(d.snapshot, name, None) if d.snapshot is not None else None
        return v if v is not None else d.totals.get(name)

    return value


def text_list(names: list[str]) -> str:
    text = ", ".join(names) if names else "none"
    return text if len(text) <= MAX_STATE_LENGTH else text[: MAX_STATE_LENGTH - 3] + "..."


def status_value(s: Snapshot) -> str | None:
    return str(s.status) if s.status != Status.UNKNOWN else None


def faults_attrs(d: PackwatchData) -> dict[str, Any] | None:
    s = d.snapshot
    if s is None:
        return None
    bits = s.fault_bits if s.fault_bits is not None else s.protection_bits
    return {
        "active": list(s.faults),
        "count": len(s.faults),
        "bits": f"0x{bits:08X}" if bits is not None else None,
    }


def alarms_attrs(d: PackwatchData) -> dict[str, Any] | None:
    s = d.snapshot
    if s is None:
        return None
    bits = s.alarm_bits if s.alarm_bits is not None else s.extra.get("alarm_bits")
    return {
        "active": list(s.alarms),
        "count": len(s.alarms),
        "bits": f"0x{bits:08X}" if bits is not None else None,
    }


def trips_value(d: PackwatchData) -> int | None:
    return sum(d.counters.counts.values()) if d.counters is not None else None


def trips_attrs(d: PackwatchData) -> dict[str, Any] | None:
    return dict(d.counters.counts) if d.counters is not None else None


def cloud_attrs(d: PackwatchData) -> dict[str, Any] | None:
    if d.cloud is None:
        return None
    return {k: d.cloud.get(k) for k in ("mode", "error", "to_cloud", "from_cloud", "dropped")}


def volts(key: str, attr: str, **kw: Any) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=snap(lambda s: getattr(s, attr)),
        **kw,
    )


def amps(key: str, attr: str, **kw: Any) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=snap(lambda s: getattr(s, attr)),
        **kw,
    )


def millivolts(key: str, attr: str, precision: int = 0) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=precision,
        value_fn=snap(lambda s: getattr(s, attr)),
    )


def celsius(key: str, attr: str, **kw: Any) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=snap(lambda s: getattr(s, attr)),
        **kw,
    )


def amp_hours(key: str, fn: Callable[[PackwatchData], Value], **kw: Any) -> PackwatchSensorEntityDescription:
    kw.setdefault("state_class", SensorStateClass.MEASUREMENT)
    return PackwatchSensorEntityDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=AMPERE_HOUR,
        suggested_display_precision=1,
        value_fn=fn,
        **kw,
    )


SENSORS: tuple[PackwatchSensorEntityDescription, ...] = (
    # ----- pack -----
    PackwatchSensorEntityDescription(
        key="voltage",
        translation_key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=snap(lambda s: s.voltage),
    ),
    PackwatchSensorEntityDescription(
        key="current",
        translation_key="current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=snap(lambda s: s.current),
    ),
    PackwatchSensorEntityDescription(
        key="power",
        translation_key="power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=snap(lambda s: s.power),
    ),
    PackwatchSensorEntityDescription(
        key="state_of_charge",
        translation_key="state_of_charge",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=snap(lambda s: s.soc),
    ),
    PackwatchSensorEntityDescription(
        key="state_of_health",
        translation_key="state_of_health",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=snap(lambda s: s.soh),
    ),
    PackwatchSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUS_OPTIONS,
        value_fn=snap(status_value),
    ),
    amp_hours("remaining_capacity", snap(lambda s: s.remaining_ah)),
    PackwatchSensorEntityDescription(
        key="remaining_energy",
        translation_key="remaining_energy",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=snap(lambda s: s.remaining_wh),
    ),
    amp_hours("full_capacity", snap(lambda s: s.full_ah)),
    amp_hours("rated_capacity", snap(lambda s: s.rated_ah), entity_category=EntityCategory.DIAGNOSTIC),
    PackwatchSensorEntityDescription(
        key="cycles",
        translation_key="cycles",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=snap(lambda s: s.cycles),
    ),
    PackwatchSensorEntityDescription(
        key="time_to_empty",
        translation_key="time_to_empty",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        value_fn=snap(lambda s: s.time_to_empty_h),
    ),
    PackwatchSensorEntityDescription(
        key="time_to_full",
        translation_key="time_to_full",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        value_fn=snap(lambda s: s.time_to_full_h),
    ),
    # ----- cells -----
    millivolts("cell_voltage_min", "cell_min"),
    millivolts("cell_voltage_max", "cell_max"),
    millivolts("cell_voltage_avg", "cell_avg", precision=1),
    millivolts("cell_voltage_delta", "cell_spread"),
    PackwatchSensorEntityDescription(
        key="cell_min_number", translation_key="cell_min_number", value_fn=snap(lambda s: s.cell_min_index)
    ),
    PackwatchSensorEntityDescription(
        key="cell_max_number", translation_key="cell_max_number", value_fn=snap(lambda s: s.cell_max_index)
    ),
    # ----- temperatures -----
    celsius("mos_temperature", "temp_mos"),
    celsius("ambient_temperature", "temp_ambient"),
    celsius("temperature_min", "temp_min"),
    celsius("temperature_max", "temp_max"),
    # ----- limits the BMS asks the inverter or charger for -----
    volts("charge_voltage_limit", "charge_voltage_limit", entity_category=EntityCategory.DIAGNOSTIC),
    amps("charge_current_limit", "charge_current_limit", entity_category=EntityCategory.DIAGNOSTIC),
    volts("discharge_voltage_limit", "discharge_voltage_limit", entity_category=EntityCategory.DIAGNOSTIC),
    amps("discharge_current_limit", "discharge_current_limit", entity_category=EntityCategory.DIAGNOSTIC),
    # ----- lifetime and energy -----
    amp_hours(
        "lifetime_charge",
        total("total_charge_ah"),
        state_class=SensorStateClass.TOTAL_INCREASING,
        needs_snapshot=False,
    ),
    amp_hours(
        "lifetime_discharge",
        total("total_discharge_ah"),
        state_class=SensorStateClass.TOTAL_INCREASING,
        needs_snapshot=False,
    ),
    PackwatchSensorEntityDescription(
        key="energy_charged",
        translation_key="energy_charged",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=lambda d: d.energy_in_kwh,
        needs_snapshot=False,
    ),
    PackwatchSensorEntityDescription(
        key="energy_discharged",
        translation_key="energy_discharged",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=lambda d: d.energy_out_kwh,
        needs_snapshot=False,
    ),
    # ----- protection -----
    PackwatchSensorEntityDescription(
        key="protections",
        translation_key="protections",
        value_fn=snap(lambda s: text_list(s.faults)),
        attr_fn=faults_attrs,
    ),
    PackwatchSensorEntityDescription(
        key="alarms",
        translation_key="alarms",
        value_fn=snap(lambda s: None if s.source == "summary" else text_list(s.alarms)),  # not in the summary
        attr_fn=alarms_attrs,
    ),
    PackwatchSensorEntityDescription(
        key="protection_trips",
        translation_key="protection_trips",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=trips_value,
        attr_fn=trips_attrs,
        needs_snapshot=False,
    ),
    # ----- diagnostics -----
    PackwatchSensorEntityDescription(
        key="packs",
        translation_key="packs",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=snap(lambda s: s.packs),
    ),
    PackwatchSensorEntityDescription(
        key="bms_clock",
        translation_key="bms_clock",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.clock,
        attr_fn=lambda d: {"drift_seconds": d.clock_drift} if d.clock is not None else None,
        needs_snapshot=False,
    ),
    PackwatchSensorEntityDescription(
        key="last_reading",
        translation_key="last_reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.last_reading,
        needs_snapshot=False,
    ),
    PackwatchSensorEntityDescription(
        key="signal_strength",
        translation_key="signal_strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.rssi,
        exists_fn=lambda c: c.connection == CONN_BLE,
        needs_snapshot=False,
    ),
    PackwatchSensorEntityDescription(
        key="cloud_relay",
        translation_key="cloud_relay",
        device_class=SensorDeviceClass.ENUM,
        options=CLOUD_STATES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.cloud.get("state") if d.cloud and d.cloud.get("state") in CLOUD_STATES else None,
        attr_fn=cloud_attrs,
        exists_fn=lambda c: c.connection == CONN_WIFI_SERVER,
        needs_snapshot=False,
    ),
)


def cell_description(n: int) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=f"cell_{n}_voltage",
        translation_key="cell_voltage",
        translation_placeholders={"cell": str(n)},
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=snap(lambda s: s.cells[n - 1] if len(s.cells) >= n else None),
    )


def temperature_description(n: int) -> PackwatchSensorEntityDescription:
    return PackwatchSensorEntityDescription(
        key=f"temperature_{n}",
        translation_key="temperature_sensor",
        translation_placeholders={"sensor": str(n)},
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=snap(lambda s: s.temps[n - 1] if len(s.temps) >= n else None),
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: PackwatchConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(PackwatchSensor(coordinator, d) for d in SENSORS if d.exists_fn(coordinator))

    cells: set[int] = set()
    temps: set[int] = set()

    @callback
    def add_per_cell_sensors() -> None:
        data = coordinator.data
        s = data.snapshot
        n_cells = max(len(s.cells) if s else 0, data.info.cell_count or 0)
        n_temps = max(len(s.temps) if s else 0, data.info.temp_count or 0)
        new = [PackwatchSensor(coordinator, cell_description(n)) for n in range(1, n_cells + 1) if n not in cells]
        new += [
            PackwatchSensor(coordinator, temperature_description(n)) for n in range(1, n_temps + 1) if n not in temps
        ]
        cells.update(range(1, n_cells + 1))
        temps.update(range(1, n_temps + 1))
        if new:
            async_add_entities(new)

    add_per_cell_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_per_cell_sensors))


class PackwatchSensor(PackwatchEntity, SensorEntity):
    """A value read from the BMS (or derived from readings)."""

    entity_description: PackwatchSensorEntityDescription

    def __init__(self, coordinator: PackwatchCoordinator, description: PackwatchSensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self.needs_snapshot = description.needs_snapshot

    @property
    def native_value(self) -> Value:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attr_fn
        return fn(self.coordinator.data) if fn else None
