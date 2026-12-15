# C3 firmware migration

C3 runs OpenWrt on the MT7628AN, not the STM8 panel MCU. Keep the panel firmware, OpenWrt, ALSA and upstream drivers as separate components. Our userspace daemon is the first replacement; the production image still defaults to the C build unless an explicit native binary is supplied.

## Candidate checks

- `mcud` source `ef34a35`: 394,420-byte MIPS32r2 soft-float ELF. The same QEMU test ran C and Rust against the firmware's userspace libraries. It covered a PTY panel, LMS, ubus, MQTT, and FIFO. Guest RSS increased from 1860 to 1992 KiB. Repeat on the board before accepting the memory budget. In the actual HA setup, MQTT for C3 is off.
- `wifi-fallback-ap`: keep the Wi-Fi setup path reachable if association fails or there is no DHCP lease. Mock tests run with the board's BusyBox in QEMU. An actual network-failure test requires a locally available fallback; don't provoke it over the sole SSH link.
- Optional DSP: keep the current ALSA extplug ABI and bypass behavior. Use the vendor-independent Rust code for our filters only. Compare PCM exactly and check CPU load on a real speaker before switching the image default.
- Historic AEC, `/dev/mem` and Telnet helpers are not in the active audio setup. An unused debug service must not be enabled just to migrate it. The original C code is useful as a regression reference.

## Before installing an image

1. Record partition layout, bootloader/recovery access, current overlay binary and configuration, and the planned way back. Export secrets only to a protected backup. Do not copy any live factory, credential, or calibration data into the build inputs.
2. Verify board ID, kernel/userspace compatibility, firmware partition budget and room for the overlay, SHA-256, metadata and signature. Do not reuse a signature from a different image. A QEMU test of the userspace package is not evidence that a new kernel boots.
3. Run a temporary daemon trial before replacing the filesystem. Check boot/stop and a recovery path, muted bring-up, all inputs, local playback/volume, C3 HA control, and battery/watchdog behavior. Use a quiet test window and keep the running C binary recoverable.
4. The 23.05.5 build pins the known C3 5.15 audio baseline for compatibility, not for long-term updates. Moving to a maintained OpenWrt release is a separate board/audio migration. Preserve C3's I2S clocks, GDMA stop behavior, watchdog and flash layout; verify in a RAM boot before flashing.
