# JBD Wi-Fi module

Many JBD-based batteries ship with a small Wi-Fi module (BW03 family) that reports to the vendor
cloud over MQTT. packwatch can take the cloud's place, so the module reports to your own machine,
with or without passing data on to the cloud.

## What the module does on its own

| Item | Behaviour |
|---|---|
| Connection | MQTT 3.1.1, plain TCP (no TLS), to the vendor's host on port 1883 |
| Identity | MQTT client ID = device ID (also used in its topics); username and password set by the vendor |
| Topics | Publishes `/bms_wifi/<id>/device/login`, `device/info`, `device/passthrough`, `plat/passthrough/reply`; subscribes to `device/login/reply`, `plat/cmd`, `plat/passthrough` |
| Without packwatch | The vendor cloud can read the BMS, send it commands (writes included) and read the module's Wi-Fi password |

## 1. Send the module to packwatch

Pick one. Both only touch the module's traffic.

**A. DNS override** (simplest): make the vendor's MQTT host name resolve to the packwatch machine.

| DNS server | Setting |
|---|---|
| AdGuard Home | Filters > DNS rewrites: `mqtt.jiabaida.com` → `192.168.1.10` |
| Pi-hole | Local DNS > DNS Records: same |
| dnsmasq / OpenWrt | `address=/mqtt.jiabaida.com/192.168.1.10` |

Then restart the module (power cycle) so it looks the name up again. If your DNS override is
global and you want the cloud relay, set `wifi.cloud_resolver` (e.g. `1.1.1.1`) so packwatch can
still find the real cloud.

**B. Router redirect** by the module's address: DNAT TCP 1883 from the module to packwatch. Works
even if the module uses a hard-coded DNS server. OpenWrt example in
[`deploy/openwrt/`](../deploy/openwrt/README.md). Give the module a fixed DHCP lease first.

## 2. Run packwatch

Quick check, no storage:

```bash
packwatch wifi --listen 0.0.0.0:1883
```

You should see `module logged in ...` within a minute, then a reading every 30 s. Add `--discover`
to print every MQTT message.

For logging, enable the server in the config:

```toml
[wifi]
enabled = true
listen = "0.0.0.0:1883"
auto_add = true            # or list modules under [[devices]] with transport = "wifi"
cloud = "off"

[[devices]]                # optional: name a module
id = "shed"
transport = "wifi"
address = "*"              # its MQTT client id, or * for the first module that connects
interval = 30
```

Port 1883 needs root or `CAP_NET_BIND_SERVICE` on Linux (the systemd unit in `deploy/` grants it).
Restrict who may connect (only the module, or only the router when it NATs the traffic): the
server refuses unknown client IDs unless `auto_add` is on, but a firewall rule is better.

## 3. Cloud relay: off, read-only or mirror

| Mode | Vendor app | What the cloud can do | Use when |
|---|---|---|---|
| `off` (default) | Shows the module offline | Nothing: the module never reaches it | You don't use the vendor app |
| `readonly` | Works (live data, history) | Read the BMS only. Its read requests reach the BMS; its writes and every portal command (`plat/cmd`: settings, Wi-Fi password, firmware) are dropped and logged as events | You want the vendor app, safely |
| `mirror` | Works fully | Everything, as without packwatch | You trust the vendor with full control |

Switch at runtime from the dashboard (BMS page) or the API:

```bash
curl -X PUT -H "Authorization: Bearer $TOKEN" -d '{"mode":"readonly"}' http://localhost:8080/api/v1/devices/shed/cloud
```

How it works: for each connected module, packwatch opens its own MQTT connection to the vendor
cloud with the module's own client ID and credentials (kept in memory only, never logged or
stored), forwards the module's messages up, and passes the cloud's requests down through the
read-only filter. packwatch's own requests are answered locally and never sent to the cloud. The
cloud's requests and packwatch's share one queue, because the module tags the BMS's next answer
with the latest request ID. If the cloud does not answer the module's login within 3 s, packwatch
answers it, so local logging continues while the cloud is down.

## Using an existing broker instead

`wifi.mode = "broker"` makes packwatch a client of your broker (e.g. Mosquitto). The broker must
accept the module's login (a listener with `allow_anonymous true` and no password file accepts any
credentials). Security: every client of that broker can then send commands to the BMS through the
module; lock it down with an ACL on `/bms_wifi/#`. The cloud relay is only available with the
embedded server.

## Troubleshooting

| Symptom | Check |
|---|---|
| Nothing connects | `packwatch wifi --discover`; is the module on Wi-Fi; did the DNS change reach it (power cycle); firewall on 1883 |
| `refused (not configured)` in the log | Enable `wifi.auto_add` or add the client ID under `[[devices]]` |
| Logged in, no readings | The module needs ~10 s after login (`wifi.settle_seconds`); check `unanswered` counts in the device view |
| Cloud relay `error: ... resolves only to this machine` | Your DNS override applies to packwatch too: set `wifi.cloud_resolver` |
| Module power-save | Its ping can be 1 s; packwatch waits 10 s per request on Wi-Fi |
