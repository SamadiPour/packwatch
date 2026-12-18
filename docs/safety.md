# Safety and privacy

## packwatch never writes to a BMS

| Layer | Guard |
|---|---|
| Code | No function builds a write frame (classic `DD 5A …`, UP function `0x79`). `tests/test_safety.py` fails if one appears |
| Every link | `Link.request()` passes each frame through `protocol.safety.check_read_only`, which allows only: classic `DD A5` reads of registers `03`, `04`, `05`, `AA` (exact frames); UP function `0x78` (read) or `0x45` (read slave data) with an empty payload and a valid CRC; the exact product-info request |
| Cloud relay (`readonly`) | The vendor cloud's requests pass the same guard; its portal commands (`plat/cmd`) and every other message are dropped and logged as `cloud` events |
| Web API | Only reads, plus changing packwatch's own state (cloud relay mode, sink switches, read now) |

Settings that need the BMS's factory mode on classic boards (protection thresholds in EEPROM) are
out of reach on purpose: entering factory mode is a write.

## Bluetooth

A board in a metal case near the edge of range may answer partially or not at all. `min_rssi` stops
packwatch from connecting (and sending anything) when the signal is weak. Only one Bluetooth client
can connect at a time.

## Wi-Fi module

| Risk without packwatch | With packwatch |
|---|---|
| The module talks plain MQTT (no TLS) to the vendor cloud | Stays on your network (`off`), or the relay passes it on (`readonly`/`mirror`) |
| The cloud can send the BMS any command, writes included | `off`: nothing reaches the module; `readonly`: reads only |
| The cloud can read the module's Wi-Fi password | `off` and `readonly` drop all portal commands |
| A general MQTT broker lets any client command the BMS | The embedded server talks only to modules; `broker` mode documents the risk |

The module's MQTT username and password are held in memory only while it is connected (for the
relay) and never logged or stored. The Wi-Fi network name in its login is discarded.

## Your data

Everything stays on your machine unless you enable an output (MQTT, InfluxDB, notifiers, the cloud
relay). The SQLite file contains identity strings (model, firmware, serial number); diagnostics and
issue reports should redact the serial (`packwatch config show` hides passwords and tokens). Exposed
dashboards: set `web.token`, and `web.auth = "all"` to require it for reads too.
