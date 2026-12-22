#!/bin/sh
# Keep the custom split rules alive: usque (re)creates table inet usque on
# start/restart, and the tun device can disappear on reconnect; re-apply the
# rules and the router-local 1.1.1.1 route within a few seconds. Also keep a
# snapshot of gfw_ip so the table rebuild does not lose smartdns-fed entries.
PATH=/usr/sbin:/usr/bin:/sbin:/bin
CACHE=/var/run/usque-gfw-ip.cache

save_cache() {
	elems=$(nft list set inet usque gfw_ip 2>/dev/null |
		sed -n '/elements = {/,/}/p' |
		sed 's/.*elements = {//; s/}.*//' |
		tr -d ' \t\n')
	[ -n "$elems" ] || return 0
	[ "$elems" = "$(cat "$CACHE" 2>/dev/null)" ] && return 0
	printf '%s\n' "$elems" > "$CACHE.tmp" && mv -f "$CACHE.tmp" "$CACHE"
}

while :; do
	if nft list table inet usque >/dev/null 2>&1; then
		need=0
		chain=$(nft list chain inet usque prerouting 2>/dev/null)
		case "$chain" in
		*@cn_ip*) : ;;
		*) need=1 ;;
		esac
		case "$chain" in
		*@gfw_ip*) : ;;
		*) need=1 ;;
		esac
		if ! ip -4 route show 1.1.1.1/32 2>/dev/null | grep -q 'dev usque'; then
			need=1
		fi
		if [ "$need" = 1 ]; then
			/etc/usque-custom/split-restore.sh >/dev/null 2>&1
		else
			save_cache
		fi
	fi
	sleep 5
done
