#!/bin/sh
# Exercise the exact MIPS Lua plug-in and mcud in a private loopback namespace.
set -eu
[ "$#" -ge 2 ] && [ "$#" -le 3 ] || { echo "Usage: $0 OPENWRT-ROM-RUNTIME MIPS-MCUD [EXTRA-MIPS-RUNTIME]" >&2; exit 2; }
root=$(CDPATH='' cd -P "$(dirname -- "$0")" && pwd)
rt=$(realpath -- "$1")
candidate=$(realpath -- "$2")
deps=$(realpath -- "${3:-$1}")
for path in "$rt/usr/sbin/uhttpd" "$rt/usr/lib/uhttpd_lua.so" "$rt/bin/ubus" "$rt/sbin/ubusd" "$candidate"; do
    test -f "$path" || { echo "Missing file: $path" >&2; exit 1; }
    readelf -h "$path" | grep -q 'o32.*mips32r2'
done
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
umask 077
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 \
    -keyout "$tmp/test.key" -out "$tmp/test.crt" -subj '/CN=c3-fixture' \
    -addext 'subjectAltName=IP:127.0.0.10,IP:127.0.0.11' 2>/dev/null
# Native shell bridge inside the sandbox only: the app still spawns the actual
# MIPS ubus CLI. No shell is added to the firmware.
cat > "$tmp/ubus" <<'STUB'
#!/usr/bin/sh
exec /usr/bin/qemu-mipsel-static -L /ow -E LD_LIBRARY_PATH=/ow/lib:/ow/usr/lib /ow/bin/ubus "$@"
STUB
chmod 700 "$tmp/ubus"
timeout 20s bwrap --ro-bind /usr /usr --dir /bin --ro-bind /usr/bin/sh /bin/sh --symlink usr/lib /lib \
    --symlink usr/lib /lib64 --ro-bind "$rt" /ow --ro-bind "$deps" /deps --ro-bind "$candidate" /candidate \
    --ro-bind "$tmp" /tls --ro-bind "$tmp/ubus" /bin/ubus \
    --ro-bind "$root/test_battery_http_wire.py" /test.py \
    --ro-bind "$root/../files/www/api.lua" /www/api.lua --dev /dev --proc /proc \
    --tmpfs /tmp --dir /etc --dir /var/run/ubus \
    --unshare-user --uid 0 --gid 0 --unshare-pid --unshare-net --die-with-parent --chdir /tmp \
    /usr/bin/python3 -I /test.py
