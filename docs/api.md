# HTTP API

Base: `http://<web.listen>`. JSON everywhere. Times are epoch seconds. Range parameters: `from`, `to`
(epoch) or `hours` (back from now).

Reads need no token unless `web.auth = "all"`. Changes (marked ✎) need `Authorization: Bearer <token>`
(or `?token=`) unless the server listens on loopback without a token and the request did not come through a reverse proxy. Nothing in this API can write
to a BMS.

| Method | Path | Returns |
|---|---|---|
| GET | `/healthz` | `{ok, devices: {id: state}}` |
| GET | `/metrics` | Prometheus text format |
| GET | `/api/v1/overview` | Version, devices, Wi-Fi server, sinks, alert rules |
| GET | `/api/v1/auth` | `{auth, token_set, changes_allowed}` |
| GET | `/api/v1/stats` | Database row counts, size, first/last reading |
| GET | `/api/v1/devices` | Device views: state, protocol, capabilities, link stats, identity, cloud relay, energy |
| GET | `/api/v1/devices/{id}` | One device view |
| GET | `/api/v1/devices/{id}/now` | Latest reading (`snapshot`) with derived values, age, bit-name tables |
| GET | `/api/v1/devices/{id}/history` | Bucketed history: `fields=voltage,current,…`, `points` (≤5000), `cells=1` adds the cell voltages of each bucket's last reading; `bucket` size and `source` (`samples` or `hourly`) |
| GET | `/api/v1/devices/{id}/samples` | Raw readings in a range (`limit` ≤ 20000) |
| GET | `/api/v1/devices/{id}/events`, `/api/v1/events` | Events: `limit`, `severity` (minimum), `kinds=a,b`, `from`, `to`, `device` |
| GET | `/api/v1/devices/{id}/counters` | Protection trip counters: latest, first seen, history |
| GET | `/api/v1/devices/{id}/config` | Latest identity / settings / totals / clock, and history (`kind`) |
| GET | `/api/v1/devices/{id}/daily` | Per-day energy in/out, Ah, SOC, voltage, cell, temperature extremes (`days`) |
| GET | `/api/v1/devices/{id}/analytics` | Per-cell statistics, resistance estimates, throughput (`hours`, default 168) |
| GET | `/api/v1/devices/{id}/raw` | Stored raw frames (hex) |
| GET | `/api/v1/devices/{id}/cloud` | Cloud relay state (Wi-Fi devices) |
| PUT ✎ | `/api/v1/devices/{id}/cloud` | `{"mode": "off"\|"readonly"\|"mirror"}` |
| POST ✎ | `/api/v1/devices/{id}/read` | `{"what": "status"\|"counters"\|"totals"\|"settings"\|"info"\|"clock"}`: read now |
| PUT ✎ | `/api/v1/sinks/{name}` | `{"enabled": true\|false}` (`mqtt`, `influxdb`) |
| GET | `/api/v1/export` | Download: `format=csv\|jsonl\|json\|influx`, `table=samples\|events\|counters\|daily`, `device`, range, `utc=1` |
| GET | `/api/v1/stream` | Server-Sent Events: `snapshot`, `event`, `state`, `counters`, `config`, `info`; `device=` filters, `topics=` selects |

## Examples

```bash
curl -s localhost:8080/api/v1/devices/house/now | jq '.snapshot | {voltage, current, soc, cell_spread}'
curl -s "localhost:8080/api/v1/devices/house/history?hours=24&points=200&fields=soc,power" | jq '.rows[0]'
curl -N localhost:8080/api/v1/stream?device=house
curl -o week.csv "localhost:8080/api/v1/export?format=csv&device=house&hours=168"
```

## Snapshot fields

`device_id, ts, source, voltage, current, power, soc, soh, remaining_ah, full_ah, rated_ah, remaining_wh,
cycles, status, cells[], balancing[], temps[], temp_mos, temp_ambient, temp_min, temp_max, charge_fet,
discharge_fet, fault_bits, alarm_bits, protection_bits, faults[], alarms[], charge_voltage_limit,
charge_current_limit, discharge_voltage_limit, discharge_current_limit, total_charge_ah,
total_discharge_ah, packs, cell_min, cell_max, cell_min_index, cell_max_index, cell_avg, cell_spread,
time_to_empty_h, time_to_full_h, extra{}`
