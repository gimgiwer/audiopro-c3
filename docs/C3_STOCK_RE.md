# C3 stock reverse engineering

[English](#english) | [Русский](#русский)

## English

The Linkplay A28 runs Linux. Its front-panel daemon talks to a separate STM8 over UART. We inspected the stock Linux side and observed some ordinary exchanges on a C3. We did not read or disassemble the STM8 firmware. Host symbols do not establish MCU internals, board wiring or full factory parity.

### References

| Input | What it identifies |
| --- | --- |
| [2021 vendor payload, WiiMu.4.2.337151](https://github.com/gimgiwer/audiopro-c3/releases/download/v4.2.337151-root/a28audiopro_20211130_stock_unmodified_uImage.bin) | Unmodified 7,922,434-byte Linux update payload. SHA-256 `11cd1ba64d0dacd77c73056f54aefcf1de1c421f2bfc0a279546a0b99936a337`. SquashFS at byte `1798914` (`0x1b7302`) in this file. |
| Separate 2016 board dump | Private 16 MiB SPI image, with rescue SquashFS at `0x16517d` and primary SquashFS at `0x36517d`. Use the primary member fingerprint below. Do not mix the stock partition addresses, 2021 file offsets or ELF addresses. |
| [Audio Pro manual](https://fccid.io/document/3681642), [internal photos](https://fccid.io/2AGNC-C3/Internal-Photos/Internal-photos-3681636), [Wiimu A28 spec](https://device.report/m/453cbe8d599cbc9c2352602cb3dd224beeb6a15d2ca2c1ce458d512f574ec9f3) | Owner-facing features, assembly photos and module pin capabilities, respectively. None is a C3 netlist. |

**Manual** describes what an owner can do. **Static** means a host parser, call site, symbol or configuration from an identified image. **Cabinet** means an observed C3 behavior, which may be on the replacement Linux host. **Fixture** means an offline test of our host software. Each has a different scope.

### Evidence matrix

| Area | Evidence | What remains open |
| --- | --- | --- |
| UART and sources | **Static/cabinet:** 57600 baud, 8N1 ASCII. Stock uses `PLM` to select and report source; C3 uses `000` Wi-Fi, `005` AUX, `006` Bluetooth. Historical source changes include `M2S+012` plus `PLM+006`, or `M2S+013` plus `PLM+005`. **Fixture:** Rust treats `M2S` as hints, not confirmed source; `M2S+001` alone does not establish Wi-Fi. | Boot/wake and all six manual transitions on stock and OpenWrt. The other Linkplay modes in the shared lookup table do not establish C3 support. |
| Panel keys, playback and volume | **Manual:** source, play/pause, volume, Bluetooth pairing, power and four Wi-Fi presets. **Static, 2021:** `PLY+PUS` → `Function_PlayPause`; `PLY+PUQ` → separate `Function_PlayPauseQueue`; `PLY+STA` → `Function_Play`. `PLY+VLU/VLD` reach volume handlers; `CHL+NXT/PRV` are channel actions. **Cabinet:** observed `VOL+nnn` counters; host `AXX+VOL+nnn` is a mirror, not gain. | Validate which extra opcodes this panel emits and when. Do not map channel commands to track skip or enable counter and step events together without a paired-event trace. Check local-source controls independently of MA. |
| Presets 1–4 | **Manual:** store by holding a preset button for about 3 seconds. **Static, 2021:** `a01controller` exports `CmplayerPlayPresetByKey` and `CmplayerPlaylistPreset`. Save notifications become `PRE+OKn`/`PRE+FFn`; recall result `KEY+RDY`/`KEY+NIL` is distinct from boot ready. **Fixture:** Rust tests separate hold feedback from optional MA recall. | The complete factory short/long key encoding, success/empty-slot feedback on the panel, persistence and save/resume for Spotify context. A request accepted by MA transport is not proof that playback started. See [presets](C3_MA_PANEL_PRESETS.md). |
| Battery, standby and power | **Static:** the 2016 and 2021 stock hosts both parse standby, wake, power-off and battery token families. 2021 dispatch routes `POW+SAV` and `POW+RES` to distinct handlers, sends `POW+OFF` to a host poweroff FIFO, and separates charge-on, charge-off, low and percentage. **Fixture:** Rust mirrors battery state and handles power-off; its idle/wake policy differs from stock. | Physical rail cut, charger transition semantics, LED state and cutoff under each power/source condition. `BAT+LOW` reports a low event, not a 15% threshold, an audible alert or an MQTT publish. |
| Boot and network indicators | **Static, 2021:** host emits `AXX+BOT+DON` and `AXX+MCU+RDY`; `STA`, `RA0`, `ETH`, `WWW` track different states. Station reports down/connected/connecting and distinguishes join, password, unsupported network, missing router and DHCP failures. The custom host infers some reporting from its default route. | Record actual LED colors, timing and patterns through setup, association without DHCP, LAN without Internet and Ethernet changes. Capture expected host-to-MCU messages separately from the visible LEDs; one route change is not four measurements. |
| I²S, AUX/Bluetooth and restreaming | **Manual:** a connected input can play to grouped speakers over Wi-Fi (Restreaming); Input Play is the TV-latency option. **Static, 2021:** host has I²S bypass control and ALSA capture-to-playback paths. **Cabinet:** historical stock ALSA registered capture; current OpenWrt has a playback-only PCM5102A card. Loopback register changes did not prove an input signal. | Which AUX/BT nets reach the module, Bluetooth restreaming, and digital audio availability without the network. The current [audio tap](C3_BEAT_TAP.md) covers Wi-Fi playback only. |
| Network playback and discovery | **Manual/static:** stock Spotify Connect, Audio Pro app/groups; the 2021 image has a Spotify controller path, an AirPlay daemon and a UPnP renderer. The current MA profile uses Squeezelite; standalone uses separate replacements. | Stock app/group interoperability, each discovery/playback path and acoustic/lyrics timing. MA integration is not a wire-compatible Linkplay replacement. |
| Recovery | **Static:** a public vendor payload and a separate private board image exist. Those can identify the host files. | Neither image proves a safe RAM boot or physical recovery path. See [flashing precautions](FLASHING.md) separately; no flash step belongs to this audit. |

In the 2021 `Function_BatteryLow` (`0x407ef4`), the explicit `low_battery.mp3` branch is for `EDIFIER_MS30A`; the generic branch requests `volume_prompt:31`. The handler does not compare the battery percentage. Neither branch proves what the C3 actually plays.

See [stock architecture](STOCK_FIRMWARE_ANALYSIS.md) for wire/driver details and [compatibility checks](C3_STOCK_PARITY.md) for replacement firmware acceptance.

### Reproduce the host checks

Use a local copy of the exact **unmodified** asset. These commands read the image and extract two named ELFs into a scratch directory; they do not execute vendor code, access the speaker or write flash. Dependencies: Bash, SquashFS tools, GNU binutils and LLVM objdump. Set `image` to the downloaded file and run the block from a terminal.

```bash
(
  set -euo pipefail
  image=/absolute/path/to/a28audiopro_20211130_stock_unmodified_uImage.bin
  tmp=$(mktemp -d)
  trap 'rm -f -- "$tmp/mv_ioguard" "$tmp/a01controller"; rmdir -- "$tmp"' EXIT

  printf '%s  %s\n' 11cd1ba64d0dacd77c73056f54aefcf1de1c421f2bfc0a279546a0b99936a337 "$image" | sha256sum -c -
  unsquashfs -processors 1 -offset 1798914 -cat "$image" system/workdir/bin/mv_ioguard > "$tmp/mv_ioguard"
  unsquashfs -processors 1 -offset 1798914 -cat "$image" system/workdir/bin/a01controller > "$tmp/a01controller"
  (
    cd "$tmp"
    sha256sum -c <<'SHA'
331092f4ac259f5350fd640b96c729c7fae6d29e88226721e0179de4975d0ea0  mv_ioguard
1241c7cb4feb9999229e09478fb7d30e83d3a52c0e726fe391b4b6343ba5e9d1  a01controller
SHA
  )

  readelf -Ws "$tmp/a01controller" | grep -E ' (CmplayerPlayPresetByKey|CmplayerPlaylistPreset|AudioCapturePlaybackThread|AudioCaptureThread|SpotifyUserCmd)$'
  llvm-objdump -d --start-address=0x416bf8 --stop-address=0x416cb4 "$tmp/mv_ioguard"
)
```

For a private 2016 dump already in your possession, run `unsquashfs -processors 1 -offset "$((0x36517d))" -cat "$board_dump" system/workdir/bin/mv_ioguard | sha256sum` with `pipefail`. Expected member SHA-256: `de0ddc185fa88384f6a9ae660fff65f56dacca34c3f77325c0e0d0b6fe6f8b28`. Do not distribute the board dump or extract boot configuration, calibration or user partitions for this comparison.

2021 ELF anchors: the transport calls above are at `0x416bf8`, `0x416c64` and `0x416ca8`; volume calls at `0x417ae0/0x417b4c`; preset result paths at `0x411f50`–`0x41210c`; standby/wake calls at `0x417130/0x417144`; battery dispatch at `0x4173f0`–`0x417424`. Boot replies start at `0x40ce24/0x40ce60`, network formatting spans `0x40d0e0`–`0x40d2a4`, and the station failure sends are at `0x4103fc`, `0x4104b0`, `0x410564`, `0x4105c8` and `0x410684`. These are addresses in this exact `mv_ioguard`, not UART data, SPI addresses or commands to send. Use the same disassembler with each address range to check the calls; a text match alone does not prove a code path. In `a01controller`, `AudioCapturePlaybackThread` loads the `snd_pcm_readi` and `snd_pcm_writei` GOT entries at `0x4356e0` and `0x4356c0` (`llvm-objdump -d --disassemble-symbols=AudioCapturePlaybackThread` plus `readelf -A`).

### Check the replacement

Run from the repository root:

```sh
cargo test --locked --manifest-path openwrt/package/utils/mcud/native/Cargo.toml panel
```

The [panel fixtures](../openwrt/package/utils/mcud/native/src/panel_tests.rs) cover source confirmation, transport, volume, battery and presets. The [QEMU PTY/LMS fixture](../tools/test_mcud_ma_panel_wire.sh) takes a private OpenWrt ROM runtime directory and a built MIPS Rust daemon; the [comparative fixture](../tools/test_mcud_parity.sh) also takes the baseline C daemon. These run with temporary UART peers and loopback services, not the physical panel, stock Linux host or STM8.

For cabinet acceptance, use a low output level and ordinary controls. Compare normal boot/wake, source changes, short/long presses, preset store/recall, normal charger connect/disconnect and network transitions against visible state. Keep UART observation passive and record only the message family and direction with the action it followed. AUX/Bluetooth capture needs a known input signal observed on the relevant RX route; a successful input switch, a register value or a capture device name does not pass that test. Do not inject a captured frame, force low battery or flash a stock image for this comparison.

## Русский

Разобрана сторона Linux на Linkplay A28 и часть обычного обмена с панелью. Прошивку STM8 не считывали и не дизассемблировали. Дамп платы с Linux 2016 года и заводской файл обновления 2021 года различаются; для сверки выше указаны отдельные смещения и контрольные суммы.

По коду подтверждены обработчики источников, кнопок, пресетов, батареи и сетевых состояний. Инструкция описывает передачу звука с подключённого входа на группу колонок по Wi-Fi. Из этого не следует, что сигнал AUX или Bluetooth доступен на цифровом входе конкретной платы: в OpenWrt подтверждён только тракт воспроизведения. Цвета и мигание индикаторов, отключение питания и полный сценарий сохранения пресетов ещё требуют проверки на колонке. Команды выше работают только с локальными файлами.
