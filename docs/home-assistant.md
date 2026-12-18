# Home Assistant integration

`custom_components/packwatch` is a Home Assistant integration for JBD battery management systems
(BMS). It reads the BMS locally over Bluetooth, a JBD Wi-Fi module, a serial-to-network bridge or a
serial adapter, and shows every value as an entity. Home Assistant's recorder keeps the history, so
the integration does not run packwatch's own database, web dashboard or alerts.

It is **read-only**: the packwatch library refuses to send anything but known read requests, and the
integration has no switch, number, button or select entity that could change the BMS.

## Contents

- [Install](#install)
- [Connection types](#connection-types)
- [Wi-Fi module setup](#wi-fi-module-setup)
- [Vendor cloud relay](#vendor-cloud-relay)
- [Options](#options)
- [Entities](#entities)
- [Events](#events)
- [Energy dashboard](#energy-dashboard)
- [Alternative: the standalone daemon with MQTT discovery](#alternative-the-standalone-daemon-with-mqtt-discovery)
- [Troubleshooting](#troubleshooting)
- [Development and tests](#development-and-tests)

## Install

Home Assistant 2025.1 or newer.

**HACS (custom repository)**

1. HACS > three-dot menu > **Custom repositories**.
2. Repository `https://github.com/SamadiPour/packwatch`, type **Integration**, **Add**.
3. Find **packwatch (JBD BMS)** in HACS, **Download**, restart Home Assistant.

**Manual copy**

1. Copy `custom_components/packwatch/` from this repository into `<config>/custom_components/packwatch/`.
2. Restart Home Assistant. Home Assistant installs the `packwatch` library from PyPI by itself.

Then **Settings > Devices & services > Add integration > packwatch (JBD BMS)**, and pick a
connection type. Add one entry per BMS.

## Connection types

| Type | Use when | What you enter | Unique per |
|---|---|---|---|
| Bluetooth | The BMS has Bluetooth and a Home Assistant Bluetooth adapter or ESPHome Bluetooth proxy is in range | Pick the discovered board, or type its address | Bluetooth address |
| Wi-Fi module, built-in server | The BMS has a JBD Wi-Fi module and TCP port 1883 is free on the Home Assistant host | Module ID (or `*`), listen port, cloud relay mode | Module ID |
| Wi-Fi module, through the MQTT broker | Same, but port 1883 is already taken by the Mosquitto add-on | Module ID (or `*`), topic root | Module ID |
| Serial-to-network bridge (TCP) | An RS485/UART-to-Ethernet or Wi-Fi adapter, ser2net or an ESPHome stream server passes the BMS's bytes through | Host and port (often 8899 or 4196) | host:port |
| Serial or RS485 adapter | A USB-UART or USB-RS485 adapter on the BMS's port is plugged into the Home Assistant host | Serial port, baud rate | Serial port |

For every type except the Wi-Fi module, the config flow connects once and asks the board what it is;
the entry is named after the model it reports.

### Bluetooth

- JBD boards that advertise a name starting with `JBD-` or the JBD service (`0xFF00`) are discovered
  automatically; a notification offers to set them up. Other boards: **Add integration >
  Bluetooth** and pick or type the address.
- Works through any adapter Home Assistant's Bluetooth integration uses, including
  [ESPHome Bluetooth proxies](https://esphome.io/components/bluetooth_proxy.html) (active connections
  must be enabled on the proxy, which is the default).
- **One client at a time.** While Home Assistant is connected, the vendor phone app cannot connect to
  the BMS over Bluetooth. Close the app before setup. To use the app now and then, turn off
  **Stay connected** in the options: Home Assistant then connects for each read and disconnects
  after it.

### Serial-to-network bridge

The bridge must pass bytes through unchanged (transparent / raw TCP server mode, 9600 8N1 for most
boards). packwatch sends one read request at a time and waits for the answer.

### Serial adapter

Prefer a stable `/dev/serial/by-id/...` path. Classic boards use the UART at 9600 baud. UP-series
boards answer on RS485 or RS232 at 9600 (some firmware 19200). The Home Assistant host needs access
to the device (Home Assistant OS: plug it in; Docker: pass it with `--device`).

## Wi-Fi module setup

A JBD Wi-Fi module connects to the vendor's cloud over MQTT (TCP 1883). To read it locally, make it
connect to Home Assistant instead:

1. **Redirect the module** (one of):
   - **Local DNS override**: in your router, Pi-hole or AdGuard Home, answer the vendor's MQTT host
     name with the IP address of your Home Assistant host. The default vendor host is
     `mqtt.jiabaida.com` (packwatch's `cloud_host` setting); if your module uses another, your DNS
     server's query log shows it.
   - **Router redirect**: a port-forward / DNAT rule that sends the module's TCP 1883 traffic to the
     Home Assistant host (match the module's MAC or IP address).
2. **Power-cycle the module** (or wait; it reconnects on its own) so it picks up the new address.
3. **Add the integration** with one of the two Wi-Fi connection types below.

The module ID is the module's MQTT client ID. Enter `*` to take the first module that connects; the
entry keeps that module until it is reloaded. With several modules, add one entry per module with
its exact ID. To find an ID: with `*`, turn on debug logging for `packwatch` and look for
`module <id> connected`; in broker mode, the ID is the topic level after `/bms_wifi/`.

### Built-in server (recommended)

The integration runs packwatch's embedded MQTT server on the listen port (default 1883) of the Home
Assistant host. It is not a general broker: it only talks to Wi-Fi modules, so no other device on
your network can send commands to the BMS through it. Several entries can share one port.

The port must be free. If the Mosquitto add-on (or another broker) already listens on 1883, either
move that broker to another port, redirect the module to a different port on your router (for
example, router DNAT from 1883 to 1884 and the built-in server on 1884), or use the MQTT broker mode.

### Through the Home Assistant MQTT broker

The module connects to the broker of Home Assistant's MQTT integration (for example the Mosquitto
add-on), and the integration subscribes to the module's topics (`/bms_wifi/<id>/device/#` and
`/bms_wifi/<id>/plat/passthrough/reply`) and publishes the read requests and the login answer.

The module logs in with its own vendor credentials, so the broker must accept any login. With the
Mosquitto add-on, add a listener without authentication, for example in the add-on's
customization folder (`/share/mosquitto/`, with `customize.active: true`):

```
listener 1884
allow_anonymous true
```

and redirect the module to port 1884 on your router. Mosquitto applies `allow_anonymous` to one
listener only when `per_listener_settings true` is set; otherwise it opens every listener. Check
the broker's effective configuration before you rely on it.

> **Security warning.** Every client of a broker that accepts anonymous logins can publish to the
> module's command topics and so send commands, including setting changes, to the BMS. packwatch
> itself only sends reads, but it cannot stop other clients. Restrict the listener to your local
> network, add an ACL on `/bms_wifi/#`, or prefer the built-in server.

The vendor cloud relay is not available in this mode (the module's cloud login is unknown on a shared
broker).

### What the module sends

- After login, packwatch polls the BMS through the module (full status with every cell, every scan
  interval; counters, totals, settings and clock less often).
- The module also pushes the BMS's own summary about once a minute (no single cells). It is used only
  when no full reading came for 90 seconds, so values stay available if polling stalls.
- Entities are unavailable until the module connects. That is normal right after setup.

## Vendor cloud relay

Built-in server only. Choose the mode at setup or later in the options; a change applies at once,
without a restart.

| Mode | Vendor cloud and app | What reaches the BMS from the cloud |
|---|---|---|
| Off (default) | No data; the module never reaches the cloud | Nothing |
| Read-only | Get the same data as before | Read requests only. Portal commands (which can include writes and reading the module's Wi-Fi password) and every other frame are dropped and reported as a `packwatch_event` |
| Mirror | Work exactly as before | Anything, including setting changes (full trust in the vendor) |

For the relay, packwatch logs in to the vendor's server with the module's own credentials (held in
memory only, never stored or logged). If your local DNS override points the vendor host at Home
Assistant, set **DNS server for the vendor cloud** to a public resolver (for example `1.1.1.1`) so the
relay finds the real server; otherwise the **Cloud relay** sensor shows `error`.

## Options

**Settings > Devices & services > packwatch > Configure**.

| Option | Default | Applies |
|---|---|---|
| Read interval | 10 s (TCP, serial), 30 s (Bluetooth, Wi-Fi) | Live |
| Protocol | Auto | Reloads the entry |
| Stay connected (Bluetooth) | On | Live |
| Vendor cloud relay (built-in server) | Off | Live |
| DNS server for the vendor cloud (built-in server) | System resolver | Reloads the entry |

Fixed cadence inside each update: trip counters every 60 s, lifetime totals every 10 min, settings
every 6 h, BMS clock and identity every 24 h. A read the board never answers is paused for an hour
after three misses.

## Entities

Values a board does not report stay `unknown`. Entity names are translatable.

### Sensors

| Entity | Unit | Notes |
|---|---|---|
| Voltage | V | Pack voltage |
| Current | A | Positive = charging |
| Power | W | Voltage x current |
| State of charge | % | Battery device class |
| State of health | % | |
| Status | | `idle`, `charging`, `discharging` |
| Remaining capacity | Ah | |
| Remaining energy | Wh | Remaining Ah x voltage |
| Full capacity | Ah | Learned full capacity |
| Rated capacity | Ah | Diagnostic |
| Cycles | | |
| Time to empty / Time to full | h | At the present current |
| Cell N voltage | mV | One per cell, added when the cell count is known |
| Lowest / Highest / Average cell voltage | mV | |
| Cell voltage difference | mV | Highest minus lowest |
| Lowest cell / Highest cell | | Cell number |
| Temperature N | °C | One per temperature sensor |
| MOSFET temperature / Ambient temperature | °C | |
| Lowest / Highest temperature | °C | |
| Charge / Discharge voltage limit | V | Diagnostic; what the BMS asks the inverter or charger for |
| Charge / Discharge current limit | A | Diagnostic |
| Lifetime charge / Lifetime discharge | Ah | From the BMS (UP series) |
| Energy charged / Energy discharged | kWh | Integrated by the integration from voltage x current between readings; kept across restarts |
| Protections | | Active protections as text (`none` when clear); attributes: list, count, raw bits |
| Alarms | | Active level-1 alarms (UP series) |
| Protection trips | | Diagnostic; total trips since manufacture, one attribute per protection |
| Packs | | Diagnostic, disabled by default |
| BMS clock | timestamp | Diagnostic; attribute `drift_seconds` |
| Last reading | timestamp | Diagnostic, disabled by default |
| Signal strength | dBm | Bluetooth only; diagnostic, disabled by default |
| Cloud relay | | Built-in server only; relay state, attributes: mode, error, message counts |

Cell voltage sensors are enabled by default: watching single cells is the main reason to read a BMS.
Disable the ones you do not need to save recorder space.

### Binary sensors

| Entity | On means |
|---|---|
| Charge switch / Discharge switch | The BMS's charge / discharge MOSFET is on |
| Balancing | At least one cell is balancing (attribute `cells`) |
| Protection active | A protection has tripped (problem) |
| Alarm active | A level-1 alarm is active (problem) |
| Heater, Current limiting | UP series; disabled by default |
| Charger detected, Load detected | UP series; disabled by default |
| Connected | The link to the BMS or module is up (diagnostic, always available; attributes: transport, protocol, capabilities) |

## Events

The integration fires `packwatch_event` on the Home Assistant event bus when something changes:
protection or alarm on/off, charge/discharge switch changes, limit changes, cycle count and health
changes, protection trip counters going up, Wi-Fi module logins, and cloud requests the read-only
relay dropped.

```yaml
event_type: packwatch_event
data:
  device_id: <device registry id>
  entry_id: <config entry id>
  kind: protection        # protection, alarm, switch, limit, cycles, health, packs, counter, link, cloud
  severity: critical      # info, warning, critical
  message: "protection on: cell over-voltage (53.40 V, +12.30 A, 98 %, ...)"
  data: {name: cell over-voltage, state: "on"}
```

Example automation:

```yaml
triggers:
  - trigger: event
    event_type: packwatch_event
    event_data:
      severity: critical
actions:
  - action: notify.notify
    data:
      message: "Battery: {{ trigger.event.data.message }}"
```

## Energy dashboard

**Settings > Dashboards > Energy > Battery systems**: energy going in = **Energy charged**, energy
going out = **Energy discharged**. Both are `total_increasing` kWh sensors computed from the readings
(trapezoidal integration of voltage x current; gaps over 10 minutes are skipped), so the faster the
read interval, the closer they track.

## Alternative: the standalone daemon with MQTT discovery

The `packwatch` daemon can run outside Home Assistant (Docker, a Raspberry Pi, an OpenWrt router)
and publish to your MQTT broker with Home Assistant MQTT discovery:

```toml
[mqtt]
enabled = true
host = "192.0.2.10"     # your broker
discovery = true
discovery_prefix = "homeassistant"
```

Choose the daemon when the BMS is far from the Home Assistant host, when you want packwatch's own
SQLite history, exports, web dashboard and alerts, or when the Wi-Fi module should be served by a
small always-on box. Choose the integration when Home Assistant is close to the BMS and you want
setup from the UI, ESPHome Bluetooth proxies and no extra service. Do not connect both to the same
BMS over Bluetooth (one client at a time); for a Wi-Fi module, run only one of them as its server.

## Troubleshooting

| Symptom | Check |
|---|---|
| Bluetooth: "Cannot connect" or entry keeps retrying | Close the vendor app; move a proxy closer (Signal strength sensor); make sure the proxy allows active connections |
| Bluetooth: not discovered | Add it from the menu with its address; some boards advertise neither a JBD name nor the JBD service |
| TCP / serial: "nothing answered like a JBD BMS" | Baud rate, A/B wiring on RS485, transparent mode on the bridge, try Protocol = classic or up |
| Wi-Fi: entities stay unavailable | The module is not reaching Home Assistant: check the DNS override (`nslookup <vendor host>` from another device) or the router rule; the module may need a power cycle |
| Wi-Fi: setup fails with "port is already in use" | Another service listens on the port: use another port with a router redirect, or the MQTT broker mode |
| Wi-Fi: values change only every minute | Polling through the module fails and only the pushed summary arrives; check the log for timeouts |
| Cloud relay shows `error` | Set a public DNS server for the vendor cloud in the options |
| Odd values | Download the diagnostics (device page > three-dot menu); serial numbers, addresses and module IDs are redacted |

Debug logging:

```yaml
logger:
  logs:
    custom_components.packwatch: debug
    packwatch: debug
```

## Development and tests

The integration tests need Home Assistant, so they live apart from the library tests
(`tests/ha/`, skipped by the main suite). From a separate virtualenv:

```sh
uv venv --python 3.13 havenv
VIRTUAL_ENV=havenv uv pip install pytest-homeassistant-custom-component aiousbwatcher -e .
havenv/bin/python -m pytest -o addopts="" tests/ha
```

If Home Assistant's Bluetooth modules fail to import, install the versions pinned in
`homeassistant/components/bluetooth/manifest.json` into the same virtualenv.

They run against packwatch's simulator: a simulated BMS behind TCP, a simulated Wi-Fi module on the
built-in server, and a module played through Home Assistant's MQTT integration.
