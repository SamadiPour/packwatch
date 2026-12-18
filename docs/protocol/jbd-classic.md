# Classic JBD protocol

Used by JBD SP/DP boards (also sold as Xiaoxiang, Overkill Solar and under many battery brands) on
UART, RS485 and Bluetooth, and still answered by UP-series boards. packwatch uses the read commands
only.

## Frames

| | Bytes |
|---|---|
| Read request | `DD A5 <register> 00 <checksum hi> <checksum lo> 77` |
| Reply | `DD <register> <status> <length> <data…> <checksum hi> <checksum lo> 77` |
| Checksum | `0x10000 − sum(bytes)` over register+length (request) or status+length+data (reply), 16 bit |
| Status | `00` = OK, `80` = error |
| Write (never sent) | `DD 5A …` |

Bluetooth: service `FF00`, notifications on `FF01`, requests written to `FF02` (without response).
Replies arrive in 20-byte notifications and are reassembled by length.

## Register 0x03: pack status

| Offset | Size | Field | Scale |
|---|---|---|---|
| 0 | 2 | Pack voltage | 10 mV |
| 2 | 2 | Current, signed, + = charging | 10 mA |
| 4 | 2 | Remaining capacity | 10 mAh |
| 6 | 2 | Nominal capacity | 10 mAh |
| 8 | 2 | Cycles | |
| 10 | 2 | Production date | bits: year−2000 (15-9), month (8-5), day (4-0) |
| 12 | 2 | Balancing, cells 1-16 | bit per cell |
| 14 | 2 | Balancing, cells 17-32 | bit per cell |
| 16 | 2 | Protection status | see below |
| 18 | 1 | Software version | |
| 19 | 1 | State of charge | % |
| 20 | 1 | Switches | bit 0 charge, bit 1 discharge |
| 21 | 1 | Cell count | |
| 22 | 1 | Temperature sensor count N | |
| 23 | 2N | Temperatures | 0.1 K (°C = (raw − 2731) / 10) |
| 23+2N | … | Newer firmware: humidity (1), alarm (2), full capacity (2, 10 mAh), remaining (2), balance current (2, mA) | read when present |

Protection bits: 0 cell over-voltage, 1 cell under-voltage, 2 pack over-voltage, 3 pack
under-voltage, 4 charge over-temperature, 5 charge under-temperature, 6 discharge over-temperature,
7 discharge under-temperature, 8 charge over-current, 9 discharge over-current, 10 short circuit,
11 front-end IC error, 12 MOSFET locked by software.

## Register 0x04: cell voltages

Two bytes per cell, mV, cell 1 first.

## Register 0x05: hardware version

ASCII string (often the board model).

## Register 0xAA: protection trip counters

Two bytes per counter, in this order: short circuit, charge over-current, discharge over-current,
cell over-voltage, cell under-voltage, charge over-temperature, charge under-temperature, discharge
over-temperature, discharge under-temperature, pack over-voltage, pack under-voltage, and on some
firmware a 12th counter of unknown meaning. The counters have no timestamps: packwatch reads them
every `counters_interval` and logs each change, which times a trip to that resolution.

## Verified

Registers 0x03, 0x04 and 0xAA were checked against a real UP16S board's replies (Bluetooth and
through its Wi-Fi module).
