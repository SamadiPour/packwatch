# OpenWrt: send a JBD Wi-Fi module to packwatch

Two ways; pick one. Replace `192.168.1.10` (packwatch), `192.168.1.20` (the module) and the module's MAC
with yours, and give the module a static DHCP lease first (Network > DHCP and DNS > Static Leases).

## DNS override (dnsmasq)

```sh
uci add_list dhcp.@dnsmasq[0].address='/mqtt.jiabaida.com/192.168.1.10'
uci commit dhcp && /etc/init.d/dnsmasq restart
```

Power-cycle the module. If you use the cloud relay, set `wifi.cloud_resolver = "1.1.1.1"` in packwatch
(the override applies to packwatch too).

## Redirect by MAC (nftables, OpenWrt 22.03+)

`/etc/nftables.d/50-jbd-module.nft` (fw4 includes this file in its `inet fw4` table):

```nft
chain jbd_module_dnat {
    type nat hook prerouting priority dstnat - 1; policy accept;
    ether saddr aa:bb:cc:dd:ee:ff tcp dport 1883 dnat ip to 192.168.1.10:1883
}
chain jbd_module_snat {
    type nat hook postrouting priority srcnat - 1; policy accept;
    ip saddr 192.168.1.20 ip daddr 192.168.1.10 tcp dport 1883 masquerade
}
```

Then `fw4 reload`. The SNAT rule is only needed when the module and packwatch share a subnet (replies
must return through the router). Add the file to `/etc/sysupgrade.conf` to keep it across upgrades.

To let packwatch accept only the router (when masquerading), firewall packwatch's port 1883 to the
router's address.
