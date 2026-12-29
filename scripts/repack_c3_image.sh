#!/usr/bin/env bash
# Update userspace on a previously verified C3 image while keeping its kernel.
set -euo pipefail

[ "$#" -eq 4 ] || {
    echo "Usage: $0 BASE_IMAGE OPENWRT_BUILDROOT MCUD_NATIVE_BIN OUTPUT_IMAGE" >&2
    exit 2
}
: "${C3_BASE_SHA256:?set the verified base image SHA-256}"
base=$(realpath -- "$1")
sdk=$(realpath -- "$2")
mcud=$(realpath -- "$3")
output=$(realpath -m -- "$4")
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
host="$sdk/staging_dir/host/bin"
[ "$base" != "$output" ] && [ ! -e "$output" ]
[ "$(sha256sum "$base" | cut -d' ' -f1)" = "$C3_BASE_SHA256" ]

# uImage header length is the only supported kernel boundary.
offset=$(
    python3 - "$base" <<'PY'
import struct
import sys
with open(sys.argv[1], "rb") as f:
    header = f.read(64)
    assert header[:4] == bytes.fromhex("27051956")
    offset = 64 + struct.unpack_from(">I", header, 12)[0]
    f.seek(offset)
    assert f.read(4) == b"hsqs"
    print(offset)
PY
)
build=$(mktemp -d "$(dirname -- "$output")/.c3-image.XXXXXX")
root="$build/root"
signed="$build/firmware.signed"
unsigned="$build/firmware.unsigned"
"$host/fwtool" -i "$build/metadata.json" "$base"
python3 - "$build/metadata.json" <<'PY'
import json
import sys
with open(sys.argv[1]) as f:
    assert "audiopro,c3" in json.load(f)["supported_devices"]
PY
"$host/unsquashfs4" -processors 4 -o "$offset" -no-xattrs -d "$root" -excludes "$base" dev/console
# All replacements are sourced from this checkout or the explicitly supplied Rust ELF.
install -m 755 "$mcud" "$root/usr/bin/mcud"
install -m 755 "$repo/files/usr/bin/librespot" "$root/usr/bin/librespot"
install -m 755 "$repo/openwrt/package/utils/mcud/files/mcud.init" "$root/etc/init.d/mcud"
install -m 600 "$repo/openwrt/package/utils/mcud/files/mcud.config" "$root/etc/config/mcud"
install -m 755 "$repo/files/etc/init.d/"{profile,profile-early,librespot} "$root/etc/init.d/"
install -m 644 "$repo/files/etc/config/"{profile,librespot,dropbear} "$root/etc/config/"
# This image always contains Rust mcud and the C3 mixer in librespot.
sed -i "s/option mixer 'alsa'/option mixer 'c3'/" "$root/etc/config/librespot"
install -m 755 "$repo/files/etc/uci-defaults/99-network-init" "$root/etc/uci-defaults/99-network-init"
install -m 755 "$repo/files/usr/bin/"{profile-auto,ha_ducking.sh,player_control.sh,smart_alarm.sh,spotify_event_handler.sh} "$root/usr/bin/"

"$host/mksquashfs4" "$root" "$build/root.squashfs" -processors 5 -noappend -nopad -root-owned \
    -comp xz -Xpreset 9 -Xe -Xlc 0 -Xlp 2 -Xpb 2 -b 256K -no-xattrs \
    -p '/dev d 755 0 0' -p '/dev/console c 600 0 0 5 1'
head -c "$offset" "$base" >"$unsigned"
cat "$build/root.squashfs" >>"$unsigned"
"$host/padjffs2" "$unsigned" 4 8 16 64 128 256
"$host/fwtool" -I "$build/metadata.json" "$unsigned"
"$host/usign" -S -m "$unsigned" -s "$sdk/key-build" -x "$build/firmware.sig"
cp "$sdk/key-build.ucert" "$build/firmware.ucert"
# OpenWrt 23.05 ucert returns 1 for a successful append; verification below is decisive.
"$host/ucert" -A -c "$build/firmware.ucert" -x "$build/firmware.sig" || true
PATH="$host:$PATH" "$host/ucert" -V -c "$build/firmware.ucert" -P "$root/etc/opkg/keys" -m "$unsigned"
cp "$unsigned" "$signed"
"$host/fwtool" -S "$build/firmware.ucert" "$signed"
[ "$(stat -c %s "$signed")" -lt 16449536 ]
for item in usr/bin/mcud usr/bin/librespot usr/bin/profile-auto etc/init.d/profile etc/init.d/mcud usr/bin/ha_ducking.sh usr/bin/player_control.sh usr/bin/smart_alarm.sh usr/bin/spotify_event_handler.sh; do
    expected=$(sha256sum "$root/$item" | cut -d' ' -f1)
    actual=$("$host/unsquashfs4" -o "$offset" -cat "$signed" "$item" | sha256sum | cut -d' ' -f1)
    [ "$expected" = "$actual" ]
done
install -m 644 "$signed" "$output"
(
    cd "$(dirname -- "$output")"
    sha256sum "$(basename -- "$output")" >"$(basename -- "$output").sha256"
)
