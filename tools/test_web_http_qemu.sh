#!/bin/sh
# Actual Lua/uhttpd request parsing through QEMU with a loopback-only network.
# Run with a local unpacked MIPS OpenWrt root; UCI/wifi effects are all stubbed.
set -eu
[ "$#" -eq 1 ] || { printf '%s\n' "Usage: $0 UNPACKED_MIPS_OPENWRT_ROOT" >&2; exit 2; }
qroot="$(CDPATH='' cd -- "$1" && pwd)"
root="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
[ -x "$qroot/usr/sbin/uhttpd" ] || exit 2
lab=$(mktemp -d)
trap 'rm -rf -- "$lab"' EXIT
printf '%s\n' "$(( $(awk '{print int($1)}' /proc/uptime) + 115 ))" >"$lab/deadline"
cat >"$lab/setup.lua" <<'LUA'
package.preload.uci = function()
    return {cursor=function() return {
        get=function(_,_,section,option)
            if section == "ap_iface" and option == "disabled" then return "0" end
        end,
        delete=function() return true end,
        set=function() return true end,
        commit=function() return true end,
    } end}
end
os.execute=function(cmd)
    assert(cmd == "(sleep 2 && /sbin/wifi reload) >/dev/null 2>&1 &")
    return 0
end
LUA
sed "s@/var/run/c3-setup/@$lab/@" "$root/files/usr/lib/audiopro/setup_api.lua" >>"$lab/setup.lua"
cat >"$lab/test" <<'INNER'
#!/bin/sh
set -eu
Q=$1 LAB=$2 WWW=$3
ip link set lo up
ip address add 10.10.10.254/24 dev lo
ip address add 10.10.10.101/24 dev lo
ip address add 192.0.2.9/24 dev lo
QEMU_LD_PREFIX="$Q" qemu-mipsel-static -E LD_LIBRARY_PATH="$Q/lib:$Q/usr/lib" "$Q/usr/sbin/uhttpd" \
    -f -p 10.10.10.254:80 -h "$WWW" -S -D -R -n 1 -N 6 -l /setup-api -L "$LAB/setup.lua" >"$LAB/server.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || :; wait "$server" 2>/dev/null || :' EXIT
for n in 1 2 3 4 5; do
    if curl --noproxy '*' -sf -m 1 --interface 10.10.10.101 'http://10.10.10.254/' >"$LAB/body"; then break; fi
    sleep 1
done
grep -q 'Connect your C3 to Wi-Fi' "$LAB/body" || { sed -n '1,12p' "$LAB/server.log"; exit 1; }
code() { curl --noproxy '*' -sS -m 3 -o "$LAB/body" -w '%{http_code}' "$@"; }
post() {
    code --interface "$1" -H "Origin: $2" -H 'X-C3-Setup: 1' \
        -H 'Content-Type: application/x-www-form-urlencoded' \
        --data 'ssid=Fixture&security=psk2&key=fixture-passphrase' "$3"
}
c=$(post 10.10.10.101 'http://10.10.10.254' 'http://10.10.10.254/setup-api?connect')
[ "$c" = 200 ] || { printf 'same-origin status=%s\n' "$c"; cat "$LAB/body"; exit 1; }
grep -q '{"ok":true}' "$LAB/body"
[ "$(post 10.10.10.101 'http://evil.invalid' 'http://10.10.10.254/setup-api?connect')" = 403 ]
[ "$(post 192.0.2.9 'http://10.10.10.254' 'http://10.10.10.254/setup-api?connect')" = 403 ]
[ "$(post 10.10.10.101 'http://10.10.10.254' 'http://10.10.10.254/setup-api/admin?connect')" = 404 ]
[ "$(code --interface 10.10.10.101 'http://10.10.10.254/api?action=flash_firmware')" = 404 ]
[ "$(code --interface 10.10.10.101 'http://10.10.10.254/api.lua')" = 404 ]
echo 'PASS actual MIPS uhttpd/Lua socket fields, POST body, scoped origin, LAN denial, no legacy route'
INNER
timeout -k 2 20 unshare -Urn sh "$lab/test" "$qroot" "$lab" "$root/files/www"
