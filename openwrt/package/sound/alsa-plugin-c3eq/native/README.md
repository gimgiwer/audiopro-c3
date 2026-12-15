# Rust c3eq

This build replaces the C implementation of the C3 ALSA PCM plugin. It uses the same shared libasound, PCM name, dynamic symbols, S32_LE samples and Q24 filter arithmetic. The default firmware package still builds the C plugin; neither the ALSA configuration nor the factory bypass changes.

Use OpenWrt 23.05.5's ramips SDK with its ALSA library staged, and nightly Rust with `rust-src`:

```sh
OPENWRT_BUILDROOT=/path/to/sdk tools/build_c3eq_rust.sh /path/to/libasound_module_pcm_c3eq.so
```

Pass `C3EQ_NATIVE_SO=/path/to/libasound_module_pcm_c3eq.so` on the OpenWrt make command line to select that binary when rebuilding `alsa-plugin-c3eq`. Clean the package before changing implementations. Leave the variable unset to restore the C build.

The plugin reads `/etc/c3eq.conf` at ALSA prepare/reset and keeps at most eight filters and eight channels. Missing, unreadable, non-regular, non-UTF-8 or over-8-KiB config falls back to pass-through. Bad rows are ignored. As in C, preamp alone does not affect samples: at least one filter must be valid.

Host checks:

```sh
cd openwrt/package/sound/alsa-plugin-c3eq/native
export CARGO_TARGET_DIR="$(mktemp -d)"
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
```

For a target smoke test, load the module through the image's libasound and send S32_LE to a null or file sink before trying the real card. The emulator test does not measure MT7628 CPU or I2S underruns.
