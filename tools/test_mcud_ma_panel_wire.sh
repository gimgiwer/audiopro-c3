#!/bin/sh
# Run only the candidate daemon against a temporary PTY and loopback LMS peer.
set -eu
if [ "$#" -ne 2 ]; then
    echo "Usage: $0 ROM-RUNTIME RUST-MCUD" >&2
    exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")" && pwd)
rt=$(realpath -- "$1")
candidate=$(realpath -- "$2")
readelf -h "$candidate" | grep -q 'o32.*mips32r2'
stub=$(mktemp)
trap 'rm -f -- "$stub"' EXIT
cat >"$stub" <<'STUB'
#!/usr/bin/sh
printf '%s\n' "$1" >> /tmp/legacy-panel-preset
STUB
chmod 700 "$stub"
timeout 20s bwrap --ro-bind /usr /usr --tmpfs /usr/bin     --ro-bind /usr/bin/python3 /usr/bin/python3     --ro-bind /usr/bin/qemu-mipsel-static /usr/bin/qemu-mipsel-static     --ro-bind /usr/bin/sh /usr/bin/sh     --ro-bind "$stub" /usr/bin/audiopro_preset_handler.sh     --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64     --ro-bind "$rt" /rt --ro-bind "$candidate" /candidate     --ro-bind "$root/test_mcud_ma_panel_wire.py" /test.py     --dev /dev --proc /proc --tmpfs /tmp --dir /etc     --unshare-user --uid 0 --gid 0 --unshare-pid --unshare-net     --die-with-parent --chdir /tmp /usr/bin/python3 -I /test.py
