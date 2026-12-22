#!/bin/sh
# Restore gfw-only WARP split routing on top of usque v4.x (table inet usque,
# which upstream rewrites to "mark all LAN traffic"). The gfw_ip/gfw_ip6 sets
# are filled at runtime by smartdns nftset (custom.conf); cn_ip comes from the
# preserved /etc/usque-split/cnip-set.nft; Google ranges are static fallback so
# client-cached IPs still work after a usque table rebuild. A snapshot of
# gfw_ip (/var/run/usque-gfw-ip.cache, saved by split-daemon.sh) is replayed
# after a rebuild so dnsmasq-cached clients keep hitting the tunnel.
set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin

CN_SET_FILE=/etc/usque-split/cnip-set.nft
CONF=/etc/usque/config.json
GFW_CACHE=/var/run/usque-gfw-ip.cache
MARK=0x7573

[ -f "$CN_SET_FILE" ] || exit 1

# Wait for the usque table (created by /usr/share/usque/route.sh prepare).
i=0
while ! nft list table inet usque >/dev/null 2>&1; do
	[ "$i" -ge 20 ] && exit 1
	i=$((i + 1))
	sleep 1
done

endpoint=$(jsonfilter -i "$CONF" -e '@.endpoint_v4' 2>/dev/null || true)
[ -n "$endpoint" ] || endpoint=162.159.198.2

if ! nft list set inet usque cn_ip >/dev/null 2>&1; then
	{ echo 'table inet usque {'; cat "$CN_SET_FILE"; echo '}'; } | nft -f - || exit 1
fi
new_gfw=0
if ! nft list set inet usque gfw_ip >/dev/null 2>&1; then
	nft add set inet usque gfw_ip '{ type ipv4_addr; flags interval; }' || exit 1
	new_gfw=1
fi
nft list set inet usque gfw_ip6 >/dev/null 2>&1 || nft add set inet usque gfw_ip6 '{ type ipv6_addr; flags interval; }' || exit 1

# Rebuild prerouting: private/endpoint and cn_ip stay direct, only static
# Google ranges and smartdns-fed gfw_ip are marked to the WARP table (257).
nft flush chain inet usque prerouting 2>/dev/null || exit 1
nft add rule inet usque prerouting iifname "br-lan" ip daddr "{ 0.0.0.0/8, 10.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4, $endpoint }" return || exit 1
nft add rule inet usque prerouting iifname "br-lan" ip daddr @cn_ip counter return comment "cn-direct" || exit 1
nft add rule inet usque prerouting iifname "br-lan" ip daddr "{ 142.250.0.0/15, 172.217.0.0/16, 192.178.0.0/15, 216.58.192.0/19, 216.239.32.0/19, 173.194.0.0/16, 74.125.0.0/16, 108.177.0.0/17, 209.85.128.0/17, 64.233.160.0/19, 66.102.0.0/20, 66.249.64.0/19, 72.14.192.0/18 }" counter meta mark set "$MARK" comment "google-warp" || exit 1
nft add rule inet usque prerouting iifname "br-lan" ip daddr @gfw_ip counter meta mark set "$MARK" comment "gfw-warp" || exit 1

# Replay the last known gfw_ip snapshot after a table rebuild.
if [ "$new_gfw" = 1 ] && [ -s "$GFW_CACHE" ]; then
	elements=$(tr -d ' \t\n' < "$GFW_CACHE")
	[ -n "$elements" ] && nft add element inet usque gfw_ip "{ $elements }" 2>/dev/null || true
fi

# Router-local DNS upstream 1.1.1.1 (DoH 443 / UDP 53) must use the tunnel,
# otherwise direct 443 is blocked and UDP 53 is poisoned on this line.
if ip link show usque >/dev/null 2>&1; then
	tun_addr=$(ip -4 -o addr show dev usque 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "inet") { split($(i + 1), a, "/"); print a[1]; exit }}')
	[ -n "$tun_addr" ] || tun_addr=172.16.0.2
	ip route replace 1.1.1.1/32 dev usque src "$tun_addr" || exit 1
fi
exit 0
