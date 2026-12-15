#!/bin/sh
set -eu

if [ "$#" -eq 0 ]; then
	for s in factory stale_ap boot bad_credentials missing_lease reload_retry ethernet_only success expired; do
		"$0" "$s"
	done
	exit
fi

scenario=$1
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
candidate=${FALLBACK_SCRIPT:-"$root/files/etc/init.d/wifi-fallback-ap"}
tmp=$(mktemp -d)
trap '[ -n "$tmp" ] && [ -d "$tmp" ] && rm -rf -- "$tmp"' EXIT
# Replace only the on-device entry points. UCI, network and all service calls are mocked.
sed -e 's@/etc/init.d/@@g' -e '/^\. \/usr\/lib\/audiopro\/setup_lease\.sh$/d' "$candidate" >"$tmp/fallback"
# shellcheck source=/dev/null
. "$tmp/fallback"

SETUP_STATE=$tmp
cfg=0 ap=1 armed=true sta=false lan=false ticks=0 reloads=0 starts=0 stops=0 commits=0 restores=0
case "$scenario" in
factory) cfg=1; ap=0; armed=false ;;
stale_ap) armed=false ;;
boot|bad_credentials) : ;;
missing_lease) cfg=1; ap=0; sta=no_lease ;;
reload_retry) cfg=1; ap=0 ;;
ethernet_only) lan=true ;;
success) : ;;
expired) touch "$SETUP_STATE/wireless.before" ;;
*) exit 2 ;;
esac

uci() {
	[ "$1" != -q ] || shift
	case "$1:$2" in
	get:wireless.ap_iface.disabled) printf '%s\n' "$cfg" ;;
	set:wireless.ap_iface.disabled=*) cfg=${2##*=} ;;
	commit:wireless) commits=$((commits + 1)) ;;
	*) return 1 ;;
	esac
}

ubus() {
	[ "$1" != -t ] || shift 2
	case "$2" in
	network.interface.wwan)
		case "$sta" in
		true) printf '%s\n' '{"up":true,"ipv4-address":[{"address":"192.0.2.8"}]}' ;;
		no_lease) printf '%s\n' '{"up":true,"ipv4-address":[]}' ;;
		*) printf '%s\n' '{"up":false,"ipv4-address":[]}' ;;
		esac ;;
	network.interface.ap)
		if [ "$ap" -eq 1 ]; then
			printf '%s\n' '{"up":true,"ipv4-address":[{"address":"10.10.10.254"}]}'
		else
			printf '%s\n' '{"up":false,"ipv4-address":[]}'
		fi ;;
	network.interface.lan)
		# A wired lease must not complete or obstruct the deliberate wireless setup.
		[ "$lan" = true ] || return 1
		printf '%s\n' '{"up":true,"ipv4-address":[{"address":"192.0.2.9"}]}' ;;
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

iw() { [ "$*" = "dev phy0-ap0 info" ] && [ "$ap" -eq 1 ]; }

wifi() {
	[ "$1" = reload ] || return 1
	reloads=$((reloads + 1))
	if [ "$scenario" = reload_retry ] && [ "$reloads" -eq 1 ]; then return 1; fi
	ap=$((1 - cfg))
}

uhttpd() {
	case "$1" in
	start) [ "$ap" -eq 1 ] || return 1; starts=$((starts + 1)) ;;
	stop) stops=$((stops + 1)) ;;
	*) return 1 ;;
	esac
}

dnsmasq() { :; }
logger() { :; }
setup_active() { [ "$armed" = true ]; }
setup_forget() { armed=false; rm -f "$SETUP_STATE/wireless.before" "$SETUP_STATE/attempt"; }
setup_restore() { restores=$((restores+1)); cfg=1; }

sleep() {
	ticks=$((ticks + 1))
	if [ "$ticks" -eq 2 ]; then
		case "$scenario" in
		bad_credentials) cfg=1; ap=0; touch "$SETUP_STATE/attempt" ;;
		success) cfg=1; ap=0; sta=true; touch "$SETUP_STATE/attempt" ;;
		expired) cfg=1; ap=0; armed=false; touch "$SETUP_STATE/attempt" ;;
		esac
	fi
	if [ "$ticks" -eq 10 ] && [ "$scenario" = success ]; then sta=false; fi
	if [ "$ticks" -eq 22 ]; then
		actual="$cfg,$ap,$reloads,$starts,$stops,$commits,$restores"
		case "$scenario" in
		factory) expected=1,0,0,0,0,0,0 ;;
		stale_ap) expected=1,0,1,0,1,1,0 ;;
		boot|ethernet_only) expected=0,1,0,1,0,0,0 ;;
		bad_credentials) expected=0,1,1,2,0,1,0 ;;
		missing_lease) expected=0,1,1,1,0,1,0 ;;
		reload_retry) expected=0,1,2,1,0,1,0 ;;
		success) expected=1,0,0,1,1,0,0 ;;
		expired) expected=1,0,1,1,1,0,1 ;;
		esac
		if [ "$actual" != "$expected" ]; then
			printf '%s: expected cfg,ap,reloads,starts,stops,commits,restores=%s got %s\n' "$scenario" "$expected" "$actual"
			exit 1
		fi
		printf 'PASS %s: %s\n' "$scenario" "$actual"
		exit 0
	fi
}
monitor
