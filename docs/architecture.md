# Architecture

packwatch is a small stack of independent layers. Each layer only knows the one below it, so the
same protocol code runs in the standalone daemon, the CLI, tests and Home Assistant.

```
                    ┌────────────────────────────────────────────────────────────┐
 outputs            │ web (REST, SSE, dashboard)  MQTT/HA  InfluxDB  Prometheus   │
                    │ alerts → ntfy / webhook / MQTT       exports (CSV, Parquet…)│
                    └──────────────▲─────────────────────────────▲───────────────┘
                                   │ bus (snapshot, event, …)    │ SQLite (WAL)
 runtime            ┌──────────────┴─────────────────────────────┴───────────────┐
 core/              │ App: config → runners; recording, change detection, energy, │
                    │ alert rules, rollups, retention, runtime overrides          │
                    │ DeviceRunner (one per BMS): schedule, reconnect, manual read│
                    └──────────────▲─────────────────────────────────────────────┘
 drivers/                          │ Snapshot, DeviceInfo, ProtectionCounters, settings
                    ┌──────────────┴──────────────┐
                    │ JbdDriver (UP + classic,     │   one driver per BMS family
                    │ auto-detected, capabilities) │
                    └──────────────▲──────────────┘
 transports/                       │ request(frame) → reply frame   (+ unsolicited frames)
                    ┌──────────────┴──────────────────────────────────────────────┐
                    │ BleLink   SerialLink   TcpLink   SimLink   WifiModuleLink     │
                    │   └──── StreamLink + FrameAssembler ───┘   ├ ModuleServer   │
                    │                                            ├ BrokerChannel  │
                    │                                            └ CloudRelay     │
                    └──────────────▲──────────────────────────────────────────────┘
 protocol/ (sans-I/O)              │ bytes
                    ┌──────────────┴──────────────────────────────────────────────┐
                    │ classic (DD A5…)  up (01 78…, 0x51)  product_info (3B 3C)     │
                    │ wifi_frames (GT06 79 79 / 78 78)  checksums  read-only guard  │
                    └─────────────────────────────────────────────────────────────┘
```

## Layers

| Layer | Package | Responsibility | Knows nothing about |
|---|---|---|---|
| Protocol | `packwatch.protocol` | Build read requests, parse and validate frames, decode payloads into model objects. Pure functions, no I/O | sockets, time, storage |
| Model | `packwatch.model` | `Snapshot`, `DeviceInfo`, `ProtectionCounters`, `Event`; units and derived values | where data came from |
| Transports | `packwatch.transports` | A `Link` sends one request at a time and returns the matching reply; unsolicited frames go to a callback. Every frame passes the read-only guard | what the bytes mean |
| Drivers | `packwatch.drivers` | Turn a link into model objects; detect the protocol; track which reads a board answers | scheduling, storage |
| Runtime | `packwatch.core` | Schedules, reconnects, change detection, alerts, energy counting, wiring | protocols |
| Storage | `packwatch.storage` | SQLite schema and migrations, batched writes, bucketed history, rollups, exports | transports |
| Outputs | `packwatch.sinks`, `packwatch.web` | MQTT with HA discovery, InfluxDB, Prometheus, REST/SSE, dashboard | transports |

## Design decisions

| Decision | Why |
|---|---|
| Read-only by construction | A logger must never change a battery. There is no write builder in the codebase; `protocol.safety.check_read_only` sits in `Link.request` and in the cloud relay, and a test fails if a write builder ever appears |
| Sans-I/O protocol layer | The same code serves asyncio, Home Assistant and tests; decoders are tested with plain bytes |
| One request at a time per link | JBD boards (and the Wi-Fi module, which tags the BMS's next answer with the latest request ID) mix up overlapping requests |
| Standard library core | `pip install packwatch` needs nothing else, so it runs on a router, a NAS or a Raspberry Pi; Bluetooth (bleak), serial (pyserial) and Parquet (pyarrow) are extras |
| SQLite, not CSV | One file, crash-safe (WAL), indexed range queries, bucketed history for any zoom level, hourly rollups that survive raw-data retention, and every tool can read it. CSV, JSON, Parquet and InfluxDB line protocol are exports |
| Embedded MQTT server for the Wi-Fi module | A general broker would let any client on the network send commands to the BMS through the module. The embedded server only talks to modules |
| Cloud relay modes | Users who want the vendor app keep it (`mirror`), users who want it safe get `readonly` (vendor sees data, can only read), everyone else `off` |
| Bus between runtime and outputs | Sinks, the web stream and alerts subscribe; a slow sink never blocks a device |
| Capabilities, not models | Boards differ by firmware. The driver tries each optional read and pauses the ones a board never answers, instead of keeping a model table |

## Data flow of one reading

1. `DeviceRunner` decides a status read is due and calls `JbdDriver.read_status()`.
2. The driver builds `01 78 10 00 10 A0 …` (UP) or `DD A5 03 …` + `DD A5 04 …` (classic) and calls `link.request()`.
3. The link checks the frame against the read-only guard, sends it, and feeds received bytes to the
   `FrameAssembler`, which returns complete, checksum-valid frames.
4. The driver decodes the reply into a `Snapshot`.
5. `App.on_snapshot` integrates energy, runs change detection (events) and alert rules, stores the
   sample (subject to `storage.sample_interval`) and publishes it on the bus.
6. MQTT, InfluxDB, the SSE stream and the Prometheus endpoint pick it up.

## Wi-Fi module path

```
 module ──MQTT──► ModuleServer ──► ModuleSession ──► WifiModuleLink ──► JbdDriver
   ▲                                   │   ▲              │
   │                                   │   └── CloudRelay ┘ (optional)
   └── login answer, 9B 06 requests ◄──┘         │
                                                 ▼
                                        vendor cloud (MQTT)
```

See [wifi-module.md](wifi-module.md) and [protocol/jbd-wifi-module.md](protocol/jbd-wifi-module.md).

## Adding a BMS family

1. Add sans-I/O frame code under `protocol/` with tests built from synthetic frames.
2. Subclass `drivers.base.BmsDriver`, return the shared model objects, register it in `drivers.DRIVERS`.
3. Extend `protocol.safety.is_read_request` with that family's read frames only.
4. Add a simulator family so the whole stack can be tested without hardware.
