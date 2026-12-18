# Storage and exports

All data lives in one SQLite file (`<data_dir>/packwatch.db`, WAL mode). Open it with any SQLite
tool, DB Browser for SQLite, Datasette, pandas (`pd.read_sql`), DuckDB (`ATTACH 'packwatch.db'`).

## Tables

| Table | One row per | Main columns |
|---|---|---|
| `devices` | device | id, name, transport, protocol, model, firmware, serial, cell_count, info (JSON), first/last seen |
| `samples` | reading | ts, source, voltage, current, power, soc, soh, remaining_ah, full_ah, cycles, status, cell_min/max (+idx), cell_avg, cell_spread, temp_min/max, temp_mos, temp_ambient, charge_fet, discharge_fet, fault_bits, alarm_bits, protection_bits, limits, lifetime Ah, `cells` (JSON array, mV), `temps` (JSON), `balancing` (JSON), `extra` (JSON: board-specific values, decoded faults/alarms, energy counters) |
| `events` | event | ts, kind, severity, message, data (JSON) |
| `counters` | change of the protection trip counters | ts, data (JSON name → count) |
| `config_history` | change of identity, settings, totals or clock | ts, kind, data (JSON), hash |
| `raw_frames` | protocol frame (optional) | ts, direction (tx/rx), data (BLOB) |
| `rollup_hourly` | device and hour | n, v/i/p/soc avg/min/max, cell min/max, spread avg/max, temps, energy_in_wh, energy_out_wh, ah_in, ah_out, cycles |
| `kv` | runtime setting | cloud relay modes, sink switches, energy totals |

Times are Unix epoch seconds (UTC). `source` is `up-status` (full UP status), `classic` (classic
basic + cells) or `summary` (the BMS's own push, no single cells; stored only when no full reading
came for 90 s).

Per-cell queries with SQLite's JSON functions:

```sql
-- cell 8 over the last day
SELECT datetime(ts, 'unixepoch', 'localtime') AS t, json_extract(cells, '$[7]') AS cell8_mv
FROM samples WHERE device_id = 'house' AND ts > strftime('%s', 'now', '-1 day');

-- which cell is most often the lowest under load
SELECT cell_min_idx, COUNT(*) FROM samples WHERE current < -20 GROUP BY 1 ORDER BY 2 DESC;
```

## Size and retention

A 16-cell pack read every 10 s is about 8,640 rows a day, roughly 2-3 MB. Settings:

| Setting | Default | Effect |
|---|---|---|
| `storage.sample_interval` | 0 | Keep at most one reading per N seconds (readings with an event are always kept) |
| `storage.retention_days` | 0 (forever) | Delete readings older than N days; hourly rollups stay, so long-term charts and daily energy remain |
| `storage.raw_retention_days` | 3 | Raw frames for debugging; 0 = do not store |
| `storage.event_retention_days` | 0 | Delete old events |

`packwatch db info|prune|vacuum|rollup|backup` manages the file. `backup` makes a consistent copy
while packwatch runs.

## Exports

| Format | Command | Notes |
|---|---|---|
| CSV | `packwatch export --format csv --since 7d -o week.csv` | One column per cell (`cell1`…) and sensor (`temp1`…); local time unless `--utc` |
| JSON Lines | `--format jsonl` | One reading per line, all fields |
| JSON | `--format json` | One array |
| Parquet | `--format parquet -o data.parquet` | Needs `packwatch[parquet]`; zstd-compressed, typed columns |
| InfluxDB line protocol | `--format influx` | Backfill: `influx write -b packwatch -f data.lp` |
| SQLite | `--format sqlite -o copy.db` | Consistent copy of everything |

`--table events|counters|daily` exports those instead of readings. The dashboard's Export page and
`GET /api/v1/export` offer CSV, JSONL, JSON and line protocol.

`packwatch import file.csv|file.jsonl [--device id]` reads packwatch exports back (to merge
databases or move between machines).
