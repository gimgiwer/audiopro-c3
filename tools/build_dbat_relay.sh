#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -z "${OPENWRT_BUILDROOT:-}" ]; then
	echo "Usage: OPENWRT_BUILDROOT=/path/to/sdk $0 /path/to/c3-dbat-relay" >&2
	exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")/.." && pwd)
STAGING_DIR=$(CDPATH='' cd -P "$OPENWRT_BUILDROOT/staging_dir" && pwd)
tc=$STAGING_DIR/toolchain-mipsel_24kc_gcc-12.3.0_musl/bin/mipsel-openwrt-linux
manifest=$root/openwrt/package/sound/c3-dbat-relay/Cargo.toml
toolchain=${DBAT_RUST_TOOLCHAIN:-nightly}
dest=$(CDPATH='' cd -P "$(dirname -- "$1")" && pwd)
out=$dest/$(basename -- "$1")
CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-"$dest/dbat-rust-target"}
mkdir -p -- "$CARGO_TARGET_DIR"
CARGO_TARGET_DIR=$(CDPATH='' cd -P "$CARGO_TARGET_DIR" && pwd)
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
CARGO_ENCODED_RUSTFLAGS=$CARGO_ENCODED_RUSTFLAGS${sep}-Clink-arg=-Wl,-z,now,-z,relro,-z,defs,-z,max-page-size=4096
export STAGING_DIR RUSTC CARGO_TARGET_DIR CARGO_TARGET_MIPSEL_UNKNOWN_LINUX_MUSL_LINKER CARGO_ENCODED_RUSTFLAGS
case "${C3_DBAT_ALBUM_PALETTE:-0}" in
0) set -- ;;
1) set -- --features album-palette ;;
*)
	echo 'C3_DBAT_ALBUM_PALETTE must be 0 or 1' >&2
	exit 2
	;;
esac
"$cargo" build --manifest-path "$manifest" --locked --offline \
	-Zbuild-std=core --target mipsel-unknown-linux-musl --release "$@"
tmp=$(mktemp "$dest/.dbat-relay.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
install -m 755 "$CARGO_TARGET_DIR/mipsel-unknown-linux-musl/release/c3-dbat-relay" "$tmp"
"$tc-strip" "$tmp"
mv -fT -- "$tmp" "$out"
sha256sum -- "$out"
