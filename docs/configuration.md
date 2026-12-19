# Configuration

packwatch reads one TOML file: `-c path`, else `./packwatch.toml`, `~/.config/packwatch/packwatch.toml`,
`/etc/packwatch/packwatch.toml`. `packwatch config init` writes a commented example;
`packwatch config check` validates; `packwatch config show` prints the result with secrets hidden.

Any string value `"env:NAME"` is read from environment variable `NAME`, `"file:/path"` from a file
(systemd credentials, Docker secrets). `PACKWATCH_WEB_TOKEN` and `PACKWATCH_DATA` override
`web.token` and the data directory.

## `[general]`

| Key | Default | Meaning |
|---|---|---|
| `data_dir` | `$PACKWATCH_DATA` or `~/.local/share/packwatch` | Database location |
| `log_level` | `info` | `debug`, `info`, `warning`, `error` |

## `[storage]`

See [storage.md](storage.md). `path` (`packwatch.db`, relative to `data_dir`), `sample_interval`,
`retention_days`, `raw_retention_days`, `event_retention_days`.

## `[[devices]]`

| Key | Default | Meaning |
|---|---|---|
| `id` | required | Short stable name (letters, digits, `-`, `_`); used in storage, topics, URLs |
| `name` | `id` | Display name |
| `transport` | required | `ble`, `wifi`, `serial`, `tcp`, `simulator` |
| `address` | required | See [transports.md](transports.md) |
| `protocol` | `auto` | `auto`, `up`, `classic` |
| `enabled` | `true` | |
| `interval` | 10 (ble), 30 (wifi), 5 (others) | Seconds between full readings |
| `counters_interval` | 60 | Protection trip counters (each read times a trip to this resolution) |
| `totals_interval` | 600 | Lifetime charge/discharge (UP) |
| `settings_interval` | 21600 | BMS configuration (UP); changes become events |
| `info_interval` | 86400 | Identity |
| `timeout` | per transport | Seconds to wait for each reply |
| `min_rssi` | 0 (off) | Bluetooth: do not connect below this signal |
| `keep_connected` | `true` | Bluetooth: `false` connects per reading so the phone app can connect in between |
| `baudrate` | 9600 | Serial |
| `up_address` | 1 | UP address on an RS485 bank |
| `cloud` | `wifi.cloud` | Wi-Fi: `off`, `readonly`, `mirror` |
| `reconnect_max` | 300 | Longest wait between reconnect attempts |

## `[wifi]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Run the module server (or broker client) |
| `mode` | `server` | `server` (embedded, recommended) or `broker` |
| `listen` | `0.0.0.0:1883` | Server address |
| `auto_add` | `true` | Log modules that are not listed under `[[devices]]` |
| `cloud` | `off` | Default relay mode |
| `cloud_host`, `cloud_port` | vendor host, 1883 | Where the relay connects |
| `cloud_resolver` | empty | DNS server for `cloud_host` when your DNS points it at packwatch |
| `settle_seconds` | 10 | Wait after the module's login before the first request |
| `[wifi.broker]` | | `host`, `port`, `username`, `password`, `tls`, `topic_root` for `mode = "broker"` |

## `[web]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | |
| `listen` | `127.0.0.1:8080` | Use `0.0.0.0:8080` for other machines, then set a token |
| `token` | empty | Needed for changes (manual read, cloud mode, sinks). Without a token, changes are allowed only when listening on loopback and the request did not pass a reverse proxy (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`) |
| `auth` | `changes` | `changes`: token for changes; `all`: token for every request; `none` |
| `cors` | `false` | Allow cross-origin requests |

## `[mqtt]`

`enabled`, `host`, `port`, `username`, `password`, `tls`, `client_id`, `base_topic` (`packwatch`),
`discovery` (`true`), `discovery_prefix` (`homeassistant`), `retain` (`true`), `min_interval` (0),
`cells` (`true`: one entity per cell and sensor). Topics: [home-assistant.md](home-assistant.md#alternative-the-standalone-daemon-with-mqtt-discovery).

## `[influxdb]`

`enabled`, `url`, `version` (2 or 1), v2: `org`, `bucket`, `token`; v1: `database`, `username`,
`password`; `measurement` (`battery`), `batch_seconds` (10), `cells` (`true`). Events go to
`<measurement>_events`.

## `[prometheus]`

`enabled` (`true`): metrics at `/metrics` on the web server.

## Alerts

```toml
[alerting]
builtin = true          # protection active, discharge/charge switch off, BMS alarm, imbalance, low charge, heat
notify = ["phone"]      # notifiers for built-in rules and serious events (trip counter up, link lost)

[notifiers.phone]
type = "ntfy"           # ntfy | webhook | mqtt | log
url = "https://ntfy.sh/your-private-topic"
token = ""              # optional bearer token
min_severity = "warning"

[[alerts]]
name = "Weak cell under load"
when = "current < -30 and cell_min < 3100"
for = "1m"              # must hold this long
severity = "warning"    # info | warning | critical
notify = ["phone"]
repeat = "1h"           # remind while still true (0 = never)
devices = []            # limit to these device ids
```

### Expression language

Comparisons `< <= > >= == !=`, `and`, `or`, `not`, `+ - * /`, parentheses, numbers, `"strings"`,
`true`/`false`. A missing value makes its comparison false (never fires by accident), and never clears
a rule: when only the BMS's summary push arrives (no single cells, sensors, balancing, alarms or protection
bits), a rule that reads one of those keeps its state until the next full reading.

| Names | Meaning |
|---|---|
| `voltage`, `current`, `power`, `soc`, `soh`, `remaining_ah`, `full_ah`, `remaining_wh`, `cycles` | Pack values (current and power positive while charging) |
| `cell_min`, `cell_max`, `cell_avg`, `cell_spread`, `cell_min_index`, `cell_max_index` | Cells (mV) |
| `cell1` … `cellN` or `cell[N]` | One cell |
| `temp_min`, `temp_max`, `temp_mos`, `temp_ambient`, `temp1` … | Temperatures (°C) |
| `charge_fet`, `discharge_fet` | Switches (true = on) |
| `faults`, `alarms` | True when any protection / alarm is active |
| `charge_current_limit`, `discharge_current_limit`, `charge_voltage_limit`, `discharge_voltage_limit` | What the BMS allows |
| `time_to_empty_h`, `time_to_full_h`, `status` (`"idle"`, `"charging"`, `"discharging"`) | Derived |
