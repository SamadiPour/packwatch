# JBD UP-series protocol

UP-series boards (UP16S and relatives, sold inside many 48 V rack and wall batteries) speak a
Modbus-like protocol on RS485/RS232 and on their Bluetooth/Wi-Fi port, besides the classic one.

Sources: [rafe-walker/jbd-up PROTOCOL.md](https://github.com/rafe-walker/jbd-up/blob/HEAD/docs/PROTOCOL.md)
and [dmitrych5's UP16S notes](https://gist.github.com/dmitrych5/e2fa4ef16b0b483808e4f4089846d0d0).
"Verified" below means checked against a real UP16S; everything else follows those notes.

## Frames

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | Address (1 = master / directly connected pack; 0xFF broadcast) |
| 1 | 1 | Function |
| 2 | 2 | Start register |
| 4 | 2 | End register |
| 6 | 2 | Payload length N (0 in read requests) |
| 8 | N | Payload |
| 8+N | 2 | CRC-16/MODBUS over bytes 0…8+N−1, low byte first |

Functions used: `0x78` read. Seen: `0x51` the BMS's own periodic summary (Bluetooth/Wi-Fi port only).
Never sent: `0x79` write. Reference request: `01 78 10 00 10 A0 00 00 7F B2`.

## Block 0x1000-0x10A0: status (verified)

| Offset | Size | Field | Scale |
|---|---|---|---|
| 0 | 2 | Pack voltage | 0.01 V |
| 4 | 4 | Current, + = charging | (raw − 300000) × 0.01 A |
| 8 | 2 | State of charge | 0.01 % |
| 10 | 2 | Remaining capacity | 0.01 Ah |
| 12 | 2 | Full-charge capacity | 0.01 Ah |
| 14 | 2 | Rated capacity | 0.01 Ah |
| 16 | 2 | MOSFET temperature | (raw − 500) × 0.1 °C |
| 18 | 2 | Board (ambient) temperature | (raw − 500) × 0.1 °C |
| 20 | 2 | Status | 0 idle, 1 charging, 2 discharging |
| 22 | 2 | State of health | % |
| 24 | 4 | Protection (level 2) bits | see below |
| 28 | 4 | Alarm (level 1) bits | see below |
| 32 | 2 | Switches | bit 0 discharge, 1 charge, 2 precharge, 3 heater, 4 fan, 5-6 dry contacts, 7 current limiting |
| 34 | 2 | External devices | bit 0 charger, 1 load, 2 switch |
| 36 | 2 | Cycles | |
| 38-46 | 2 each | Highest cell number, highest mV, lowest number, lowest mV, average mV | |
| 48-56 | 2 each | Hottest sensor, temperature, coldest sensor, temperature, average | (raw − 500) × 0.1 °C |
| 58 | 2 | Charge voltage limit (what the BMS asks the inverter for) | 0.1 V |
| 60 | 2 | Charge current limit | 0.1 A |
| 62 | 2 | Discharge voltage limit | 0.1 V |
| 64 | 2 | Discharge current limit | 0.1 A |
| 66 | 2 | Cell count N | |
| 68 | 2N | Cell voltages | mV |
| T=68+2N | 2 | Temperature sensor count M | |
| T+2 | 2M | Temperatures | (raw − 500) × 0.1 °C |
| T+4+2M | 2 | Balancing cells | bit per cell |
| T+6+2M | 2 | Firmware | high.low |
| T+8+2M | 30 | Pack serial | ASCII |
| T+38+2M | 2 | Packs in parallel | |
| T+40+2M | 2 | Packs online | bit per pack |
| T+44+2M | 2 | CAN protocol | 0 Pylon, 1 Growatt, 2 Goodwe, 3 Sofar, 4 Victron, 5 Voltronic, 6 LXP, 7 Deye, 8 Ginlong, 9 SMA, 10 VMII, 11 SRNE, 12 INVT, 13 Soroups, 14 Must, 15 Aiswei |
| T+46+2M | 2 | RS485 protocol | 0 Pylon, 1 Growatt, 2 Voltronic, 3 LXP, 4 Deye, 5 INVT, 6 SRNE, 7 IY-Power, 8 SMK, 9 PACE, 10 HNJD, 11 SAKO, 12-15 EXT-06…09 |

Protection bits: 0 cell over-voltage, 1 cell under-voltage, 2 pack over-voltage, 3 pack
under-voltage, 4-5 charge over-current 1/2, 6-7 discharge over-current 1/2, 8 charge over-temp,
9 charge under-temp, 10 discharge over-temp, 11 discharge under-temp, 12 MOSFET over-temp, 13 ambient
over-temp, 14 ambient under-temp, 15 cell voltage difference, 16 temperature difference, 17 SOC low,
18 short circuit, 19 cell offline, 20 temperature sensor failure, 21 charge MOSFET fault, 22 discharge
MOSFET fault, 23 current limiting anomaly, 24 aerosol, 25 full-charge protection, 26 AFE
communication, 27 reverse connection.

Alarm bits: 0 cell over-voltage, 1 cell under-voltage, 2 pack over-voltage, 3 pack under-voltage,
4 charge over-current, 5 discharge over-current, 6 charge over-temp, 7 charge under-temp, 8 discharge
over-temp, 9 discharge under-temp, 10 MOSFET over-temp, 11 ambient over-temp, 12 ambient under-temp,
13 cell voltage difference, 14 temperature difference, 15 SOC low, 16 EEPROM fault, 17 RTC abnormal,
18 full-charge protection.

## Block 0x2000-0x2050: capacity and configured limits (verified)

| Offset | Field | Scale |
|---|---|---|
| 0, 2, 4 | Rated, full, remaining capacity | 0.01 Ah |
| 6 | State of charge | 0.01 % |
| 8 | State of health | % |
| 10 | Cycles | |
| 12, 14 | Cycle fall-off factor, cycle factor (%) | |
| 16 | Lifetime charge (4 bytes) | 0.1 Ah |
| 20 | Lifetime discharge (4 bytes) | 0.1 Ah |
| 24 | Self-power factor | |
| 26-41 | OCV table: 4 × (mV, SOC %) | |
| 42, 44, 46, 48 | Configured charge V, charge A, discharge V, discharge A | 0.1 V / 0.1 A |
| 50 | Cell count | |
| 52 | Shunt resistance | µΩ |
| 54 | Temperature sensor count | |
| 56, 58 | Hardware short-circuit current (A) and delay (µs) | |
| 60, 62 | Capacity algorithm flags, function configuration bits | |

## Other read blocks (not verified)

| Block | Content | packwatch |
|---|---|---|
| 0x1C00-0x1CA0 | Balance start/delta mV, heater start/stop, full-charge voltage and current, BMS code, dates, pack serial, manufacturer, sleep voltage/delay/current, balance mode, protocol and baud codes | Decoded into settings (`full_charge_current_raw` kept raw: sources disagree on its scale) |
| 0x1800-0x1900 | Protection thresholds | Stored raw (layout not public), compared over time |
| 0x2800-0x280F | Real-time clock (y, m, d, h, min, s) | Drift over 5 min raises an event |
| 0x2810-0x283C | Model id, hardware revision, firmware major/minor/patch, model and project strings | Identity |
| 0x2400-0x2450 | Wi-Fi module information | Not used |
| 0x3000-0x3102 | Raw status and control registers | Not used |

## Function 0x51: summary (verified)

The BMS pushes this on its Bluetooth/Wi-Fi port every minute (interval is a BMS setting).

| Offset | Field | Scale |
|---|---|---|
| 0 | Pack voltage | 0.01 V |
| 2 | Current, signed | 0.1 A |
| 4, 6 | SOC, SOH | % |
| 8 | Ambient temperature | 0.1 K |
| 10, 12 | Highest, lowest cell | mV |
| 14, 16 | Highest, lowest temperature | 0.1 K |
| 18 | Switches | bit 0 charge, bit 1 discharge (note: other order than 0x1000) |
| 20, 22 | Remaining, full capacity | 0.1 Ah |
| 24 | Packs | |
| 28 | Cycles | |
| 30 | Protection bits (4 bytes) | as 0x1000 |
| 35, 37, 39, 41 | Highest cell #, lowest cell #, hottest sensor #, coldest sensor # | |
| 42, 44 | CAN and RS485 protocol | |

## Product information (3B 3C) (verified)

Request: `3B 3C 00` + 7 zero bytes + `01 00` + CRC-16/MODBUS (big-endian, over bytes 2-11) + `0D`.
Reply: `3B 3C 01` + 7 zero bytes + command + length + TLVs + CRC (big-endian, over bytes 2 to the end
of the TLVs) + `0D`. TLV tags: 1 unknown, 2 model, 3 firmware, 4 serial.
