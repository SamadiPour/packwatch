# packwatch

**Local, read-only logger for JBD battery management systems.** Read your battery over Bluetooth, its
Wi-Fi module, RS485/serial or a network bridge; keep every reading in SQLite; watch it on a live
dashboard; get alerts; feed Home Assistant, InfluxDB or Prometheus; export anything. Nothing leaves
your network unless you want it to, and packwatch can never change a setting on your battery.

JBD boards sit inside a large share of LiFePO4 batteries (12 V, 24 V and 48 V rack and wall packs) sold
under many brands, plus Xiaoxiang and Overkill Solar boards.

[![packwatch dashboard: a pack's live state, tiles and all 16 cells](docs/images/dashboard-dark.png)](https://samadipour.github.io/packwatch/)

## Features

| | |
|---|---|
| **Connections** | Bluetooth LE · JBD Wi-Fi module (packwatch replaces the vendor cloud) · USB serial / RS485 · TCP serial bridges · simulator |
| **Protocols** | UP series (UP16S…) and classic JBD, auto-detected; all cells, temperatures, protection and alarm bits, switches, balancing, inverter limits, lifetime Ah, protection trip counters, settings, BMS clock |
| **Cloud control** | Wi-Fi module cloud relay: **off** (local only), **read-only** (vendor app keeps working, the cloud can only read), **mirror**; switchable at runtime |
| **Storage** | SQLite (WAL, crash-safe), hourly rollups that outlive raw-data retention, energy in/out per hour and day |
| **Export** | CSV (one column per cell) · JSON Lines · JSON · Parquet · InfluxDB line protocol · SQLite copy · import back |
| **Dashboard** | Live tiles, cell bars with balancing, charts from 1 hour to months and a cell heatmap that drag back and forward in time, events, health analytics, BMS settings, export; no cloud, no CDN |
| **Events & alerts** | Protection on/off, alarms, switches, BMS current limits, trip counters, settings changes, link loss; rules like `cell_spread > 80 and current < -20` held for `2m` → ntfy, webhook, MQTT |
| **Analytics** | Per-cell offsets, which cell is weakest, balancing share, pack and per-cell resistance estimates, throughput, equivalent cycles |
| **Integrations** | Home Assistant (custom integration, or MQTT discovery), MQTT, InfluxDB 1/2, Prometheus `/metrics`, REST API + Server-Sent Events |
| **Safety** | Read-only by construction: a guard on every link, no write code anywhere, tested |
| **Footprint** | Pure Python standard library core (runs on a Raspberry Pi, NAS or router); Bluetooth, serial and Parquet are extras |

## Quick start

Live demo: https://samadipour.github.io/packwatch/

```bash
pip install 'packwatch[ble]'          # add [serial], [parquet] or [all] as needed
packwatch demo                        # try the dashboard with simulated batteries
packwatch scan                        # find JBD boards over Bluetooth
packwatch read --ble AA:BB:CC:DD:EE:FF --what all
packwatch monitor --ble AA:BB:CC:DD:EE:FF
```

Log continuously:

```bash
packwatch config init                 # writes packwatch.toml; add your [[devices]]
packwatch run                         # dashboard on http://localhost:8080
```

```toml
[[devices]]
id = "house"
transport = "ble"                     # or wifi, serial, tcp
address = "AA:BB:CC:DD:EE:FF"
interval = 10
```

JBD Wi-Fi module: point it at packwatch with a DNS override or router rule, then `packwatch wifi`
shows it within a minute; see [docs/wifi-module.md](docs/wifi-module.md).

Docker, systemd and OpenWrt files are in [`deploy/`](deploy/).

## Home Assistant

Two ways, pick one:

- **Integration** (HACS custom repository): Bluetooth (including ESPHome Bluetooth proxies), Wi-Fi
  module, serial and TCP, with config flow, energy sensors for the Energy dashboard, diagnostics.
  [docs/home-assistant.md](docs/home-assistant.md)
- **packwatch daemon + MQTT discovery**: `[mqtt] enabled = true`; every value appears as an entity,
  and you keep packwatch's own history, dashboard and exports.

## Documentation

| | |
|---|---|
| [Connecting](docs/transports.md) | Bluetooth, serial, TCP, which protocol a board speaks |
| [Wi-Fi module](docs/wifi-module.md) | Redirecting the module, cloud relay modes, broker mode |
| [Configuration](docs/configuration.md) | Every setting, alert rules and their expression language |
| [Storage and exports](docs/storage.md) | Schema, retention, SQL examples, export formats |
| [HTTP API](docs/api.md) | REST, live stream, metrics |
| [Home Assistant](docs/home-assistant.md) | Integration and MQTT discovery |
| [Safety and privacy](docs/safety.md) | Why packwatch cannot change your battery; what stays private |
| [Architecture](docs/architecture.md) | Layers, data flow, adding a BMS family |
| [Protocols](docs/protocol/) | Classic, UP series, Wi-Fi module |
| [Development](docs/development.md) | Tests, simulators, release |

## Status

Beta. The decoders for the UP status, capacity and summary blocks, the classic registers and the
Wi-Fi module protocol were checked against a real UP16S board and its BW03 module; other blocks
follow published community notes and are marked as such in [docs/protocol](docs/protocol/). Reports
of other boards are welcome (open a "New board" issue).

packwatch is not affiliated with JBD (Dongguan Jiabaida) or any battery brand.

## License

MIT
