"""SQLite schema and migrations. PRAGMA user_version holds the schema version."""

from __future__ import annotations

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE devices (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        transport TEXT,
        address TEXT,
        protocol TEXT,
        model TEXT,
        firmware TEXT,
        hardware TEXT,
        serial TEXT,
        cell_count INTEGER,
        temp_count INTEGER,
        info TEXT,               -- JSON: full DeviceInfo
        first_seen REAL,
        last_seen REAL
    );

    CREATE TABLE samples (
        id INTEGER PRIMARY KEY,
        device_id TEXT NOT NULL,
        ts REAL NOT NULL,
        source TEXT,
        voltage REAL, current REAL, power REAL,
        soc REAL, soh REAL, remaining_ah REAL, full_ah REAL, cycles INTEGER, status TEXT,
        cell_min INTEGER, cell_min_idx INTEGER, cell_max INTEGER, cell_max_idx INTEGER,
        cell_avg REAL, cell_spread INTEGER,
        temp_min REAL, temp_max REAL, temp_mos REAL, temp_ambient REAL,
        charge_fet INTEGER, discharge_fet INTEGER,
        fault_bits INTEGER, alarm_bits INTEGER, protection_bits INTEGER,
        charge_v_limit REAL, charge_a_limit REAL, discharge_v_limit REAL, discharge_a_limit REAL,
        total_charge_ah REAL, total_discharge_ah REAL,
        cells TEXT,              -- JSON array, mV
        temps TEXT,              -- JSON array, degrees C
        balancing TEXT,          -- JSON array of cell numbers
        extra TEXT               -- JSON object, board-specific values
    );
    CREATE INDEX samples_device_ts ON samples (device_id, ts);

    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        device_id TEXT NOT NULL,
        ts REAL NOT NULL,
        kind TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        data TEXT
    );
    CREATE INDEX events_device_ts ON events (device_id, ts);
    CREATE INDEX events_ts ON events (ts);

    CREATE TABLE counters (
        id INTEGER PRIMARY KEY,
        device_id TEXT NOT NULL,
        ts REAL NOT NULL,
        data TEXT NOT NULL        -- JSON object name -> count; a row only when something changed
    );
    CREATE INDEX counters_device_ts ON counters (device_id, ts);

    CREATE TABLE config_history (
        id INTEGER PRIMARY KEY,
        device_id TEXT NOT NULL,
        ts REAL NOT NULL,
        kind TEXT NOT NULL,       -- info | settings | totals | clock
        data TEXT NOT NULL,
        hash TEXT NOT NULL
    );
    CREATE INDEX config_device_kind_ts ON config_history (device_id, kind, ts);

    CREATE TABLE raw_frames (
        id INTEGER PRIMARY KEY,
        device_id TEXT NOT NULL,
        ts REAL NOT NULL,
        direction TEXT NOT NULL,  -- tx | rx
        data BLOB NOT NULL
    );
    CREATE INDEX raw_device_ts ON raw_frames (device_id, ts);

    CREATE TABLE rollup_hourly (
        device_id TEXT NOT NULL,
        hour REAL NOT NULL,       -- epoch of the hour's start
        n INTEGER NOT NULL,
        v_avg REAL, v_min REAL, v_max REAL,
        i_avg REAL, i_min REAL, i_max REAL,
        p_avg REAL, p_min REAL, p_max REAL,
        soc_avg REAL, soc_min REAL, soc_max REAL,
        cell_min INTEGER, cell_max INTEGER, spread_avg REAL, spread_max INTEGER,
        temp_min REAL, temp_max REAL, temp_mos_max REAL,
        energy_in_wh REAL, energy_out_wh REAL, ah_in REAL, ah_out REAL,
        cycles INTEGER,
        PRIMARY KEY (device_id, hour)
    );

    CREATE TABLE kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        ts REAL NOT NULL
    );
    """,
]

SAMPLE_COLUMNS = [
    "device_id", "ts", "source", "voltage", "current", "power", "soc", "soh", "remaining_ah", "full_ah",
    "cycles", "status", "cell_min", "cell_min_idx", "cell_max", "cell_max_idx", "cell_avg", "cell_spread",
    "temp_min", "temp_max", "temp_mos", "temp_ambient", "charge_fet", "discharge_fet", "fault_bits",
    "alarm_bits", "protection_bits", "charge_v_limit", "charge_a_limit", "discharge_v_limit",
    "discharge_a_limit", "total_charge_ah", "total_discharge_ah", "cells", "temps", "balancing", "extra",
]

# Numeric columns the history API may aggregate.
HISTORY_FIELDS = (
    "voltage", "current", "power", "soc", "soh", "remaining_ah", "full_ah", "cell_min", "cell_max", "cell_avg",
    "cell_spread", "temp_min", "temp_max", "temp_mos", "temp_ambient", "charge_v_limit", "charge_a_limit",
    "discharge_v_limit", "discharge_a_limit", "total_charge_ah", "total_discharge_ah", "cycles",
)
