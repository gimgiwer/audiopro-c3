#!/bin/sh
# Cross-build against OpenWrt's musl and target libraries, not the host libc.
set -eu

if [ "$#" -ne 1 ] || [ -z "${OPENWRT_BUILDROOT:-}" ]; then
	echo "Usage: OPENWRT_BUILDROOT=/path/to/sdk $0 /path/to/mcud" >&2
	exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")/.." && pwd)
STAGING_DIR=$(CDPATH='' cd -P "$OPENWRT_BUILDROOT/staging_dir" && pwd)
tc=$STAGING_DIR/toolchain-mipsel_24kc_gcc-12.3.0_musl/bin/mipsel-openwrt-linux
st=$STAGING_DIR/target-mipsel_24kc_musl
manifest=$root/openwrt/package/utils/mcud/native/Cargo.toml
toolchain=${MCUD_RUST_TOOLCHAIN:-nightly}
dest=$(CDPATH='' cd -P "$(dirname -- "$1")" && pwd)
out=$dest/$(basename -- "$1")
CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-"$dest/mcud-rust-target"}
mkdir -p -- "$CARGO_TARGET_DIR"
CARGO_TARGET_DIR=$(CDPATH='' cd -P "$CARGO_TARGET_DIR" && pwd)

if [ ! -x "$tc-gcc" ] || [ ! -f "$st/usr/lib/libubus.so" ]; then
	echo 'The SDK needs mcud target libraries in staging_dir/target-mipsel_24kc_musl.' >&2
	exit 1
fi
cargo=$(rustup which --toolchain "$toolchain" cargo)
RUSTC=$(rustup which --toolchain "$toolchain" rustc)
RUSTDOC=$(rustup which --toolchain "$toolchain" rustdoc)
CARGO_TARGET_MIPSEL_UNKNOWN_LINUX_MUSL_LINKER=$tc-gcc
sep=$(printf '\037')
# Cargo's separator keeps SDK paths with spaces intact.
flags=${CARGO_ENCODED_RUSTFLAGS:-${RUSTFLAGS:-}}
if [ -z "${CARGO_ENCODED_RUSTFLAGS:-}" ] && [ -n "${RUSTFLAGS:-}" ]; then
	flags=$(printf '%s' "$flags" | tr ' ' "$sep")
fi
CARGO_ENCODED_RUSTFLAGS=${flags:+$flags$sep}-Ctarget-feature=-crt-static
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-msoft-float${sep}-Zlocation-detail=none
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Lnative=$st/usr/lib${sep}-Lnative=$st/lib
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-Wl,-rpath-link,$st/usr/lib:$st/lib
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-Wl,-z,now,-z,relro
export STAGING_DIR RUSTC RUSTDOC CARGO_TARGET_DIR CARGO_TARGET_MIPSEL_UNKNOWN_LINUX_MUSL_LINKER
export CARGO_ENCODED_RUSTFLAGS
export CARGO_PROFILE_RELEASE_OPT_LEVEL=${CARGO_PROFILE_RELEASE_OPT_LEVEL:-z}

features=openwrt
case "${MCUD_ALBUM_PALETTE:-0}" in
0) ;;
1) features=$features,album-palette ;;
*)
	echo 'MCUD_ALBUM_PALETTE must be 0 or 1' >&2
	exit 2
	;;
esac
"$RUSTC" --version --verbose
"$cargo" build --manifest-path "$manifest" --locked --offline \
	-Zbuild-std=std,panic_abort -Zbuild-std-features=optimize_for_size --target mipsel-unknown-linux-musl --release --features "$features"
tmp=$(mktemp "$dest/.mcud-rust.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
install -m 755 "$CARGO_TARGET_DIR/mipsel-unknown-linux-musl/release/mcud" "$tmp"
"$tc-strip" "$tmp"
"$STAGING_DIR/host/bin/sstrip" "$tmp"
mv -fT -- "$tmp" "$out"
sha256sum -- "$out"
