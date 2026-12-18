# JBD Wi-Fi module protocol (BW03 family)

Found by observing a module and its vendor server; verified with module firmware `JBD.BW03.01.011`.
Setup and cloud modes: [../wifi-module.md](../wifi-module.md).

## Transport

MQTT 3.1.1 over plain TCP to the vendor's host, port 1883. Client ID = device ID (also the `<id>`
in topics). Username and password set by the vendor. Keepalive 120 s. QoS 0.

| Direction | Topic | Content |
|---|---|---|
| module → server | `/bms_wifi/<id>/device/login` | Login, every ~7 s until answered |
| server → module | `/bms_wifi/<id>/device/login/reply` | Login answer |
| module → server | `/bms_wifi/<id>/device/info` | Product information, after login |
| module → server | `/bms_wifi/<id>/device/passthrough` | A BMS frame the module forwards on its own (the 0x51 summary, sometimes classic 0x03) |
| server → module | `/bms_wifi/<id>/plat/passthrough` | Request to the BMS |
| module → server | `/bms_wifi/<id>/plat/passthrough/reply` | The BMS's answer |
| server → module | `/bms_wifi/<id>/plat/cmd` | Portal commands (settings, Wi-Fi credentials, firmware); never sent by packwatch |

## Frames

Payloads are hex text (uppercase from the server) of GT06-style frames:

```
79 79 <len: 2> <type: 2> <content> <serial: 2> <CRC-16/X-25: 2> 0D 0A    (long)
78 78 <len: 1> <type: 1> <content> <serial: 2> <CRC-16/X-25: 2> 0D 0A    (short)
```

`len` counts from the type to the CRC; the CRC covers `len` … `serial`.

| Type | Meaning | Content |
|---|---|---|
| `01` (short) | Login | 2 bytes, 6-byte module MAC, 4 bytes, then length-prefixed strings: module firmware, BMS Bluetooth name, Wi-Fi network name |
| `94 01` | Device info | Product-info reply (`3B 3C …`) |
| `9C 03` | Forwarded BMS frame | One BMS frame |
| `9B 06` | Request / reply | BMS frame + 4-byte request ID; the reply carries the same ID |

Login answer: `78 78 05 01 <serial> <CRC> 0D 0A`, sent as uppercase hex text.

## Behaviour worth knowing

| Item | Detail |
|---|---|
| Request ID tagging | The module tags the BMS's next answer with the latest request ID. Its own summary can come back as the "reply", and overlapping requests swap replies. Send one request at a time and check that the reply matches the request |
| Ignored types | `9C 03`, `9B 03` or a request without an ID gets no answer |
| Settle time | Requests right after login may be lost; packwatch waits 10 s |
| Power save | Ping times up to ~1 s; allow 10 s per request |
| Trust | The module executes whatever its MQTT server sends, writes included |
