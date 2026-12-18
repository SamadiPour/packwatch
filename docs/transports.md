# Connecting to a BMS

| Transport | Install | `transport` | `address` | Notes |
|---|---|---|---|---|
| Bluetooth LE | `pip install 'packwatch[ble]'` | `ble` | MAC (Linux, Windows) or UUID (macOS) from `packwatch scan` | One client at a time |
| JBD Wi-Fi module | nothing | `wifi` | module client ID or `*` | See [wifi-module.md](wifi-module.md) |
| USB serial / RS485 | `pip install 'packwatch[serial]'` | `serial` | `/dev/ttyUSB0`, `COM3` | `baudrate` (9600) |
| Serial-to-network bridge | nothing | `tcp` | `host:port` | ser2net, ESPHome stream server, RS485-to-Ethernet adapters |
| Simulator | nothing | `simulator` | time speed-up factor | For trying things out |

`protocol = "auto"` (default) tries the UP protocol first and falls back to classic. Set `up` or
`classic` to skip the probe.

## Bluetooth

```bash
packwatch scan                       # JBD boards, strongest first
packwatch read --ble AA:BB:CC:DD:EE:FF --what all
packwatch monitor --ble AA:BB:CC:DD:EE:FF
```

| Topic | Detail |
|---|---|
| GATT | Service `FF00`; notifications on `FF01`; writes (read requests) on `FF02` |
| Range | Boards inside a metal case answer poorly beyond a few metres. Set `min_rssi` (e.g. -80) so packwatch does not connect, and so sends nothing, when the signal is too weak |
| Sharing with the phone app | Only one client can connect. `keep_connected = false` connects for each reading and disconnects in between, so the phone can connect while packwatch sleeps |
| Linux | BlueZ 5.55+; the user needs access to the `bluetooth` group or run as root |
| macOS | The first scan asks for Bluetooth permission for the app running packwatch (Terminal, iTerm, ...). Started from an app without that permission, macOS stops the process (exit 134, SIGABRT): run it from a terminal app and allow Bluetooth |
| Home Assistant | Use the integration (BLE through HA's Bluetooth stack and ESPHome proxies) or run packwatch with MQTT discovery |

## Serial and RS485

Classic boards: UART port, 9600 8N1, 3.3 V TTL; use a USB-UART adapter (TX↔RX, GND). UP-series
boards: RS485 (RJ45 pins 1/8 B−, 2/7 A+, 3/6 GND on many packs) or RS232, 9600 8N1 (some firmware
19200). On a parallel bank the master answers for itself at address 1; `up_address` selects
another pack where supported.

## Serial-to-network bridges

Anything that passes raw bytes between TCP and the BMS port works:

```toml
[[devices]]
id = "rack"
transport = "tcp"
address = "192.168.1.50:8899"
```

## Which protocol does my board speak?

| Board | Classic (DD A5) | UP (01 78) | Product info (3B 3C) | Summary push (0x51) |
|---|---|---|---|---|
| JBD SP/DP series, Xiaoxiang, Overkill Solar | yes | no | no | no |
| JBD UP series (UP16S…) | yes | yes | yes | Wi-Fi/BT port |

packwatch detects this by itself; `packwatch read --what all` shows what answered
(`capabilities` in the device view).
