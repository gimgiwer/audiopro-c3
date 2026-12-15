#!/bin/sh
set -eu

if [ "$#" -eq 0 ]; then
	for scenario in clean boot bad_credentials missing_lease reload_retry; do
		"$0" "$scenario"
	done
	exit
fi

scenario=$1
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
candidate=${FALLBACK_SCRIPT:-"$root/files/etc/init.d/wifi-fallback-ap"}
tmp=$(mktemp -d)
trap '[ -n "$tmp" ] && [ -d "$tmp" ] && rm -f -- "$tmp/fallback" && rmdir -- "$tmp"' EXIT
# Replace only the on-device service entry points; no writes to real interfaces.
sed 's@/etc/init.d/@@g' "$candidate" >"$tmp/fallback"
# shellcheck source=/dev/null
. "$tmp/fallback"

cfg=0
ap=1
client=false
l2=false
ticks=0
reloads=0
starts=0
commits=0
case "$scenario" in
clean)
	cfg=1
	ap=0
	client=true
	;;
boot | bad_credentials) ;;
missing_lease)
	cfg=1
	ap=0
	client=no_lease
	l2=true
	;;
reload_retry)
	cfg=1
	ap=0
	;;
*) exit 2 ;;
esac

uci() {
	[ "$1" != -q ] || shift
	case "$1:$2" in
	get:wireless.ap_iface.disabled) printf '%s\n' "$cfg" ;;
	get:profile.main.mode) printf '%s\n' smarthome ;;
	get:profile.main.disable) printf '%s\n' uhttpd ;;
	set:wireless.ap_iface.disabled=*) cfg=${2##*=} ;;
	commit:wireless) commits=$((commits + 1)) ;;
	*) return 1 ;;
	esac
}

ubus() {
	[ "$1" != -t ] || shift 2
	case "$2" in
	network.interface.wwan)
		if [ "$client" = true ]; then
			printf '%s\n' '{"up": true,"ipv4-address":[{"address":"192.168.1.8"}]}'
		elif [ "$client" = no_lease ]; then
			printf '%s\n' '{"up": true,"ipv4-address":[]}'
		else
			printf '%s\n' '{"up": false,"ipv4-address":[]}'
		fi
		;;
	network.interface.lan) printf '%s\n' '{"up":false,"ipv4-address":[]}' ;;
	*) return 1 ;;
	esac
}

jsonfilter() {
	case "$4" in
	'@.up') printf '%s\n' "$2" | jq -r '.up // false' ;;
	'@["ipv4-address"][0].address') printf '%s\n' "$2" | jq -r '.["ipv4-address"][0].address // empty' ;;
	*) return 1 ;;
	esac
}

iw() {
	case "$*" in
	'dev phy0-ap0 info') [ "$ap" -eq 1 ] ;;
	'dev phy0-sta0 link') [ "$l2" = false ] || printf '%s\n' 'Connected to test AP' ;;
	*) return 1 ;;
	esac
}

wifi() {
	[ "$1" = reload ] || return 1
	reloads=$((reloads + 1))
	if [ "$scenario" = reload_retry ] && [ "$reloads" -eq 1 ]; then
		return 1
	fi
	ap=$((1 - cfg))
}

uhttpd() {
	[ "$1" != start ] || starts=$((starts + 1))
}

dnsmasq() { :; }
logger() { :; }

sleep() {
	ticks=$((ticks + 1))
	if [ "$scenario" = bad_credentials ] && [ "$ticks" -eq 2 ]; then
		# The portal disabled itself before trying the new credentials.
		cfg=1
		ap=0
	fi
	if [ "$ticks" -eq 22 ]; then
		actual="$cfg,$ap,$reloads,$starts,$commits"
		case "$scenario" in
		clean) expected=1,0,0,0,0 ;;
		boot) expected=0,1,0,1,0 ;;
		bad_credentials) expected=0,1,1,2,1 ;;
		missing_lease) expected=0,1,1,1,1 ;;
		reload_retry) expected=0,1,2,1,1 ;;
		esac
		if [ "$actual" != "$expected" ]; then
			printf '%s: expected cfg,ap,reloads,portal,commits = %s; got %s\n' "$scenario" "$expected" "$actual"
			exit 1
		fi
		printf '%s: %s\n' "$scenario" "$actual"
		exit 0
	fi
}

monitor
