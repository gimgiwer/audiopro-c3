# mcud UART

The default build uses the C framer in `src/uart.h`. Set `MCUD_UART_LIB` to link the Rust framer instead. Both consume one byte at a time and hand complete `MCU+` frames to the same `process_mcu_command`. The service loop, mixer, MQTT, ubus and Music Assistant client still run in C.

## Host tests

From this directory, choose a build directory outside the source tree:

```sh
export CARGO_TARGET_DIR="$(mktemp -d)"
cargo test --locked --lib
cargo build --locked --release
cc -I../src tests/frames.c -o "$CARGO_TARGET_DIR/test-c"
cc -I../src -DMCUD_RUST_UART tests/frames.c "$CARGO_TARGET_DIR/release/libmcud_uart.a" -o "$CARGO_TARGET_DIR/test-rust"
"$CARGO_TARGET_DIR/test-c"
"$CARGO_TARGET_DIR/test-rust"
```

## OpenWrt on the C3

Use nightly Rust with `rust-src` to build `core` for little-endian MIPS32r2, o32, soft float. Keep host-specific CPU flags out of this build.

```sh
export CARGO_TARGET_DIR="$(mktemp -d)"
RUSTC="$(rustup which --toolchain nightly rustc)" rustup run nightly cargo build --locked -Zbuild-std=core --release --target mipsel-unknown-linux-musl
export MCUD_UART_LIB="$CARGO_TARGET_DIR/mipsel-unknown-linux-musl/release/libmcud_uart.a"
```

Pass `MCUD_UART_LIB="$MCUD_UART_LIB"` on the OpenWrt make command line when rebuilding the mcud package. Clean the package before switching framers or replacing the archive. Leave the variable unset to build with C alone.
