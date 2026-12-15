#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -z "${OPENWRT_BUILDROOT:-}" ]; then
	echo "Usage: OPENWRT_BUILDROOT=/path/to/sdk $0 /path/to/libasound_module_pcm_c3eq.so (or libasound_module_pcm_c3tap.so)" >&2
	exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")/.." && pwd)
STAGING_DIR=$(CDPATH='' cd -P "$OPENWRT_BUILDROOT/staging_dir" && pwd)
tc=$STAGING_DIR/toolchain-mipsel_24kc_gcc-12.3.0_musl/bin/mipsel-openwrt-linux
st=$STAGING_DIR/target-mipsel_24kc_musl
manifest=$root/openwrt/package/sound/alsa-plugin-c3eq/native/Cargo.toml
toolchain=${C3EQ_RUST_TOOLCHAIN:-nightly}
dest=$(CDPATH='' cd -P "$(dirname -- "$1")" && pwd)
out=$dest/$(basename -- "$1")
CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-"$dest/c3eq-rust-target"}
mkdir -p -- "$CARGO_TARGET_DIR"
CARGO_TARGET_DIR=$(CDPATH='' cd -P "$CARGO_TARGET_DIR" && pwd)

if [ ! -x "$tc-gcc" ] || [ ! -f "$st/usr/lib/libasound.so" ]; then
	echo 'The SDK needs the staged target ALSA library.' >&2
	exit 1
fi

cargo=$(rustup which --toolchain "$toolchain" cargo)
RUSTC=$(rustup which --toolchain "$toolchain" rustc)
CARGO_TARGET_MIPSEL_UNKNOWN_LINUX_MUSL_LINKER=$tc-gcc
sep=$(printf '\037')
flags=${CARGO_ENCODED_RUSTFLAGS:-${RUSTFLAGS:-}}
if [ -z "${CARGO_ENCODED_RUSTFLAGS:-}" ] && [ -n "${RUSTFLAGS:-}" ]; then
	flags=$(printf '%s' "$flags" | tr ' ' "$sep")
fi
CARGO_ENCODED_RUSTFLAGS=${flags:+$flags$sep}-Ctarget-feature=-crt-static
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-msoft-float${sep}-Zlocation-detail=none
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Lnative=$st/usr/lib
# The ramips image uses 4 KiB pages; do not pad RELRO to a 64 KiB boundary.
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-Wl,-z,now,-z,relro,-z,defs,-z,max-page-size=4096
export STAGING_DIR RUSTC CARGO_TARGET_DIR CARGO_TARGET_MIPSEL_UNKNOWN_LINUX_MUSL_LINKER
export CARGO_ENCODED_RUSTFLAGS

case "$out" in
*/libasound_module_pcm_c3tap.so) set -- --features dbat-tap ;;
*) set -- ;;
esac
"$cargo" build --manifest-path "$manifest" --locked --offline \
	-Zbuild-std=core --target mipsel-unknown-linux-musl --release "$@"
tmp=$(mktemp "$dest/.c3eq-rust.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
install -m 755 "$CARGO_TARGET_DIR/mipsel-unknown-linux-musl/release/libasound_module_pcm_c3eq.so" "$tmp"
"$tc-strip" "$tmp"
mv -fT -- "$tmp" "$out"
sha256sum -- "$out"
