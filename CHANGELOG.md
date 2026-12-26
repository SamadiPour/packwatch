# Changelog

All notable changes. Format: [Keep a Changelog](https://keepachangelog.com/), versions: [SemVer](https://semver.org/).

## [0.1.0] - unreleased

### Added
- JBD UP-series and classic protocols, auto-detected; product information; the BMS's summary push.
- Transports: Bluetooth LE, JBD Wi-Fi module (embedded MQTT server or existing broker), serial/RS485, TCP bridges.
- Wi-Fi cloud relay: off, read-only (vendor sees data, can only read), mirror.
- Read-only guard on every link and on the relay.
- SQLite storage with hourly rollups, energy integration, retention; exports to CSV, JSON Lines, JSON, Parquet,
  InfluxDB line protocol and SQLite; import of exports.
- Change detection (protection, alarms, switches, limits, cycles, trip counters, settings, BMS clock drift).
- Alert rules with a small expression language; ntfy, webhook, MQTT and log notifiers.
- Web dashboard (charts that drag through time, 24-hour clock), REST API, Server-Sent Events, Prometheus metrics.
- MQTT publisher with Home Assistant discovery; InfluxDB writer.
- Home Assistant custom integration (HACS).
- CLI: run, demo, scan, read, monitor, wifi, decode, export, import, db, last, events, config, simulate.
- Battery, BMS, Wi-Fi module and serial-bridge simulators.
