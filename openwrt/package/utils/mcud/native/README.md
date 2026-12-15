# Native mcud

This is the Rust userspace daemon for the Audio Pro C3. It replaces the OpenWrt process, not the speaker's STM8 firmware. It links the image's ALSA, Mosquitto, libubus and libubox libraries; it does not run or link the C daemon.

The OpenWrt package builds the C version unless given a prebuilt `MCUD_NATIVE_BIN`. Keep that default until the standalone build passes on the speaker. Never run both daemons against the same UART, ubus object or MQTT topics.

## Build and test

From the repository root, use the OpenWrt 23.05.5 SDK with the target libraries staged and a nightly Rust toolchain with `rust-src`:

```sh
OPENWRT_BUILDROOT=/path/to/sdk tools/build_mcud_rust.sh /path/to/output/mcud
tools/test_mcud_parity.sh /path/to/rom-runtime /path/to/mcud-c /path/to/output/mcud
```

The parity runner uses a private network namespace, pseudoterminal, local broker and test LMS peer with the image's MIPS libraries. It does not open the speaker UART or exercise real playback, sleep, the watchdog or the amplifier. Keep a hash-verified copy of the running overlay binary before any board trial. The ROM copy may be older.

For host unit tests, run `cargo test --locked` in this directory. With host ALSA, Mosquitto, libubus and libubox installed, `cargo test --locked --features openwrt` also tests the mixer curve. Use a build directory outside the source tree.

## I/O ownership

The main loop drives UART, FIFO, mixer, MQTT, ubus and LMS on one thread. DNS lookup for an explicitly configured LMS hostname can use a separate short-lived worker. The panel state machine emits actions; it does not own any file descriptor or send a command itself.

Before announcing unmute at startup the daemon must write a known Master level. If no Master control is available, it keeps the software mute state, skips the startup play indication and retries ALSA initialization. This does not claim an electrical mute of the amplifier or analog inputs.

## Music Assistant event status

The smarthome profile can set `mcud.main.ma_event_status=1` after the paired Music Assistant status bridge is running for this exact Squeezelite identity. The init script passes `MCUD_MA_EVENT_STATUS=1` to Rust; the opt-in still requires MA ownership (`-o`). A launcher can set the same variable when testing without the init script. The default stays compatible with existing Music Assistant versions.

Rust resolves the player as before, then subscribes with `c3listen1 ?` over the existing LMS TCP connection. The first authoritative snapshot marks the route ready. No periodic `status` or `mixer volume ?` is sent in this mode, and ordinary command echoes are not state updates. Returning from a confirmed AUX/Bluetooth source to confirmed Wi-Fi requests one fresh snapshot on the same connection. Readiness timeouts and TCP reconnect use bounded intervals; an unsupported bridge does not turn polling back on.

Roll back by clearing the C3 opt-in before removing the MA bridge. This setting does not change Spotify buffers, physical source rules, player commands, or the separately enabled album-palette lease.
