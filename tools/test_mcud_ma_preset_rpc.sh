#!/bin/sh
# Actual MIPS ubus daemon, Rust mcud, temporary PTY and loopback MA CLI only.
set -eu
if [ "$#" -ne 2 ]; then
	echo "Usage: $0 ROM-RUNTIME RUST-MCUD" >&2
	exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")" && pwd)
rt=$(realpath -- "$1")
candidate=$(realpath -- "$2")
readelf -h "$candidate" | grep -q 'o32.*mips32r2'
[ -x "$rt/sbin/ubusd" ] && [ -x "$rt/bin/ubus" ]
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
stub=$fixture/preset
printf '%s\n' 'root:x:0:0:fixture:/root:/bin/sh' >"$fixture/passwd"
printf '%s\n' 'root:x:0:' >"$fixture/group"
cat >"$stub" <<'STUB'
#!/usr/bin/sh
printf '%s\n' "$1" >> /tmp/legacy-panel-preset
STUB
chmod 700 "$stub"
timeout -k 2 28 bwrap --ro-bind /usr /usr --tmpfs /usr/bin \
	--ro-bind /usr/bin/python3 /usr/bin/python3 \
	--ro-bind /usr/bin/qemu-mipsel-static /usr/bin/qemu-mipsel-static \
	--ro-bind /usr/bin/sh /usr/bin/sh \
	--ro-bind "$stub" /usr/bin/audiopro_preset_handler.sh \
	--symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
	--ro-bind "$rt" /rt --ro-bind "$candidate" /candidate \
	--ro-bind "$root/test_mcud_ma_preset_rpc.py" /test.py \
	--dev /dev --proc /proc --tmpfs /tmp --dir /etc --dir /var/run/ubus \
	--ro-bind "$fixture/passwd" /etc/passwd --ro-bind "$fixture/group" /etc/group \
	--unshare-user --uid 0 --gid 0 --unshare-pid --unshare-net \
	--die-with-parent --chdir /tmp /usr/bin/python3 -I /test.py
