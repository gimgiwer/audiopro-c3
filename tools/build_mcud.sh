#!/bin/sh
# Use a populated OpenWrt 23.05.5 staging tree, not the host libraries.
set -eu
root=$(CDPATH='' cd -P "$(dirname "$0")/.." && pwd)
buildroot=${OPENWRT_BUILDROOT:-"$root/openwrt-src"}
STAGING_DIR=$(CDPATH='' cd -P "$buildroot/staging_dir" && pwd) || {
	echo 'Set OPENWRT_BUILDROOT to the OpenWrt build tree or SDK.' >&2
	exit 1
}
export STAGING_DIR
tc=$STAGING_DIR/toolchain-mipsel_24kc_gcc-12.3.0_musl/bin/mipsel-openwrt-linux
st=$STAGING_DIR/target-mipsel_24kc_musl
src=${1:-"$root/openwrt/package/utils/mcud/src/mcud.c"}
out=${2:-"${TMPDIR:-/tmp}/mcud.built"}
set --
if [ -n "${MCUD_UART_LIB:-}" ]; then
	set -- -DMCUD_RUST_UART -Wl,--gc-sections -lgcc_s "$MCUD_UART_LIB"
fi

# Some staging trees lack the SONAME links for transitive dependencies.
tmp=$(mktemp -d "$(dirname -- "$out")/.mcud.XXXXXXXX")
trap 'rm -f -- "$tmp/mcud" "$tmp/libcares.so.2" "$tmp/libjson-c.so.5"; rmdir -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
for so in libcares.so.2 libjson-c.so.5; do
	[ ! -e "$st/usr/lib/$so" ] || continue
	for real in "$st/usr/lib/$so".*; do
		[ -f "$real" ] || continue
		ln -s "$real" "$tmp/$so"
		break
	done
done

# Match the firmware's CONFIG_USE_MIPS16 and CONFIG_USE_SSTRIP.
"$tc-gcc" -Os -pipe -mno-branch-likely -mips32r2 -mtune=24kc \
	-mips16 -minterlink-mips16 \
	-fno-caller-saves -fno-plt -msoft-float -fstack-protector -Wall -Wextra \
	-I"$st/usr/include" -o "$tmp/mcud" "$src" "$@" \
	-L"$st/usr/lib" -L"$st/lib" -L"$tmp" \
	-Wl,-znow -Wl,-zrelro "-Wl,-rpath-link=$st/usr/lib:$st/lib:$tmp" \
	-lasound -lmosquitto -lubus -lubox -lblobmsg_json
"$tc-strip" "$tmp/mcud"
"$STAGING_DIR/host/bin/sstrip" "$tmp/mcud"
mv -fT -- "$tmp/mcud" "$out"
sha256sum -- "$out"
