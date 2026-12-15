# Audio Pro Addon C3 (Linkplay A28 V01) Stock Firmware Architecture & Hardware Analysis

Static analysis of the Audio Pro Addon C3's factory firmware and historical
runtime observations. Linkplay userspace supports multiple OEM designs:
a handler in a shared binary is not proof of the C3 board wiring. See the [evidence index and reproduction commands](C3_STOCK_RE.md). The STM8 firmware is outside this analysis.

## Baselines

- The [public 2021 release asset](https://github.com/gimgiwer/audiopro-c3/releases/download/v4.2.337151-root/a28audiopro_20211130_stock_unmodified_uImage.bin)
  named `a28audiopro_20211130_stock_unmodified_uImage.bin` (4.2.337151) has SHA-256
  `11cd1ba64d0dacd77c73056f54aefcf1de1c421f2bfc0a279546a0b99936a337`.
  Its SquashFS starts at byte 1798914 (0x1b7302). Use this asset, not the separately
  named modified image, to reproduce the 2021 static analysis below.
- The separate 16 MiB board dump contains **2016** SquashFS filesystems at
  0x16517d (rescue) and 0x36517d (primary). It is device-specific and not a
  distributable firmware image. The primary `mv_ioguard` starts with SHA-256
  `de0ddc18`, not the 2021 `331092f4`. Do not mix addresses across builds.
- The [Audio Pro manual](https://fccid.io/document/3681642) establishes the
  user-facing behavior. The [manufacturer's internal photos](https://fccid.io/2AGNC-C3/Internal-Photos/Internal-photos-3681636)
  provide a board reference, not a netlist.

The read-only inputs are suitable for comparing functionality. None of these
observations verifies a physical recovery procedure or authorizes flashing.

---

## 1. Audio Subsystem (ALSA & I2S)

* **Kernel Sound Card (`cat /proc/asound/cards`):**
  ```text
  0 [mtksnd         ]: noop - mtk_snd
                        mtk_snd (noop)
  ```
* **PCM Device (`cat /proc/asound/pcm`):**
  ```text
  00-00: mtk pcm noop-0 :  : playback 1 : capture 1
  ```
* **Hardware I2S Registers during active playback (`cat /proc/pcm_debug`):**
  ```text
  ========== playback info =============
  pcm_start:1
  period_size:0x1000
  dma_area:0xa3f00000
  ========== I2S Reg. info =============
  0x00 = 0xe1054040   (I2S Control: Enabled, Master mode, internal clock, 16-bit 44.1/48 kHz)
  0x04 = 0x0
  0x08 = 0x0
  0x0c = 0x00001003   (TX DMA enabled, FIFO depth)
  0x10 = 0x00001003   (RX DMA enabled)
  ```
* **Key Takeaway for OpenWrt Porting:**
  - The stock ALSA driver registered playback and capture through a dummy codec. The current DTS uses `simple-audio-card` with the playback-only `ti,pcm5102a` driver. The current ALSA card exposes one playback PCM and no capture PCM.
  - Network audio from the current Music Assistant profile goes through Squeezelite, the ALSA `squeeze_in` and `squeeze_srv` controls, Master, and dmix to the SoC's I²S TX. Neither the old dummy codec nor the current playback driver identifies all chips on the main board. The claimed Linux-controlled TAS57xx is not supported by the observed card or DTS.
  - The SoC DMA controller (`CONFIG_DMA_RALINK=y` / `Ralink_DMA` on IRQ 7) is mandatory for continuous I2S streaming without dropouts.

---

## 2. Power, Volume & Amplifier Control (MCU Protocol)

* **Microcontroller Communication (STM8 / Linkplay MCU):**
  - Communicates via UART `/dev/ttyS0` @ **57600 baud, 8N1** (verified in NVRAM: `wiimuuartconfig=57600,8,N,1`).
  - Serial console port is `/dev/ttyS1` @ 57600 (`console=ttyS1,57600n8`).
* **Linkplay MCU ASCII Protocol Commands:**
  - Volume: `AXX+VOL+020\n` (range `000` to `100`) - a **state mirror, not an
    attenuator**. Stock scaled the samples in software (`liblpml_alsa.so`:
    `gain_Q16 = vol * 65536 / 100`, noise-shaped dither) and only told the MCU where
    the number landed, so the LED ring and the app agree; sending it changes no
    loudness on either firmware. Ours does the same with an ALSA softvol.
  - Play / pause is the `PLY` family: `AXX+PLY+00%d` (`MCUCommandSend` id 17) and the
    raw `AXX+PLY+PUS\n` that `GNOTIFY=PLM_PAUSE` sends through the passthrough id 35.
    That misleading notify name is where this file's old "PLM is play/pause" claim
    came from; it was wrong.
  - The inspected stock Linux host uses `PLM` for source selection. No `AXX+INP+*` command was found in that rootfs; its absence says nothing about unpublished STM8 handlers.

### 2.1 Input switching (`PLM` = play **source** mode)

Recovered from `system/workdir/bin/mv_ioguard`. Both directions are numeric:

| direction | wire | meaning |
| --- | --- | --- |
| host → MCU | `AXX+PLM+%03d` (`MCUCommandSend` id 1) | user picked a source; fed by `GNOTIFY=PLAY_SOURCE_MODE:<n>` (`cmdSocket_recive` `0x410c28`) |
| host → MCU | `AXX+PLM-%03d` (id 38) | the box switched by itself; fed by `GNOTIFY=PLAY_AUTO_SWITCH:<n>` |
| host → MCU | `AXX+PLM+GET` (id 27) | ask the MCU |
| MCU → host | `MCU+PLM+nnn` | MCU picked a source (front-panel key) |
| MCU → host | `MCU+PLM+GET` | MCU asks us; stock answers id 1 with its own mirror at `cfg+968` (`ParseCommonMCUEvent` `0x41783c`) |

Values ≥ 101 go out as `AXX+PLM+FFF` — the dispatcher range-checks with
`sltiu v0,a3,101` at `0x40cf5c`.

Inbound `MCU+PLM+nnn` becomes event 12, which is `Function_SwitchMode`
(`0x0040720c`). It turns the three digits into a name and writes
`setPlayerCmd:switchmode_by_mcu:<name>` into the FIFO `/tmp/Requesta01controller`,
where `a01controller` does the actual switch:

```
000 wifi   004 udisk    005 line-in   006 bluetooth  007 mirror   008 optical
009 RCA    010 co-axial 011 FM        012 line-in2   013 XLR      015 HDMI
014 switch_DAC_by_mcu:TFcard         017 cd
```

Historical C3 serial captures show the MCU announcing Bluetooth with
`M2S+012` followed by `PLM+006`, and AUX with `M2S+013` followed by
`PLM+005`. These are source events, not audio samples. `M2S+001` appeared
with different sources and is not sufficient to classify Wi-Fi.

If the app is not up yet it falls back to `key_id_press:mode` on
`/tmp/RequestGoheadCmd`; an unknown code goes to `/tmp/pusheventinfo` as
`ButtonEvent:mode`. The same function is reached from the app side by
`GNOTIFY=INPUTMODESWITCH` (`0x4151f4`). Five OEM projects (`BUSH_31326`,
`JENSEN_31324`, `KS_31330`, `TIBO_31322/3`) remap code `016` to a different event;
the C3 is not one of them.

### 2.2 Linkplay loopback support is not proof of line-in wiring

`MCU+BYP+nnn` → event 64 → `Function_I2SBypassMode` (`0x004076c0`) writes
`i2sbypasson` (`001`/`002`) or `i2sbypassoff` (`000`) to the same FIFO.
`a01controller` then calls `WMUtil_Set_I2SByPassMode()` in `lib/libmvmsg.so`
(`0x4a60`), which is nothing but:

```c
fd = open("/dev/i2s_config", O_RDWR);
ioctl(fd, on ? 0x2005 : 0x2004, arg);
close(fd);
```

`/dev/i2s_config` is created by `system/workdir/live.sh:98` as
`mknod /dev/i2s_config c 221 0`; siblings are `WMUtil_Set_I2SMode` (0x2001/0x2002)
and `WMUtil_Set_I2SFormat` (0x2006/0x2007). This proves the Linkplay
software can ask for RX→TX hardware loopback; it does not prove that the C3
routes its AUX jack or Bluetooth receiver to the Linkplay SDI pin. Source
handling via `PLM` is control, not a PCM path. There is also code for a software
capture→playback thread, which is what
`!!!Exception: line-in mode is playing, not i2sbypass, but thread has quit` refers
to.

Our own `patches/835-asoc-add-mt7620-support.patch` already carries that bit:
`I2S_REG_CFG1_EXTLBK BIT(30)` at `CFG1` offset `0x18`, plus the whole RX side
(`CFG0_RX_EN BIT(20)`, `capture_dma_data`, RX threshold/overrun interrupts). The card exposes no capture PCM with the current codec binding. The `I2S External Loopback` control changes `EXTLBK` and `RX_EN` in the driver; it does not create a capture device. The driver reapplies the bits on stream start because the format setup would otherwise clear `EXTLBK`.

Measured on the running board:

| state | `CFG0` | `CFG1` |
| :--- | :--- | :--- |
| off, idle | `e0054040` | `00000000` |
| on, idle | `e0154040` | `40000000` |
| on, playing | `e1154040` | `40000000` |

So the switch does what it says and the bit survives a stream start. What it does
not answer is whether the jack is wired to anything: with `RX_EN` on, `INT_STATUS`
stays `0`, `FF_STATUS` stays `00001003` and `RREG` reads `0` — which is equally
what a bypass that never touches the RX FIFO would look like. The historical
stock snapshot registered one capture PCM; current OpenWrt exposes playback
only. A working stock input, or a registered capture PCM with no signal test,
does not establish a capture path. Proving one requires board-level tracing or
a known input signal observed at the Linkplay RX pin / captured as PCM. Until
then, no AUX/Bluetooth audio is promised to the light analyzer.

[The C3 manual's Restreaming section](https://fccid.io/2AGNC-C3/User-Manual/User-manual-3681642.pdf#page=9) documents sending a connected input to grouped speakers over Wi-Fi. The 2021 controller has separate capture and capture-to-playback threads with ALSA read and write calls, and distinguishes grouped from standalone line-in. That establishes a stock software capture path. It does not show which signal reached the input of the Linkplay module in this cabinet.

[The A28 module spec, §§2.1 and 2.3](https://device.report/m/453cbe8d599cbc9c2352602cb3dd224beeb6a15d2ca2c1ce458d512f574ec9f3) documents separate I²S input and output pins and several ways to route AUX and Bluetooth through an external codec. It does not show which nets this speaker uses. The exact AUX and Bluetooth routes, the availability of Bluetooth restreaming, and the behavior of each local input with the Linkplay module asleep remain unverified.

### 2.3 Boot and network indicators

The 2021 controller has distinct boot-complete and ready messages. Its network handlers keep station state (`STA`), setup AP (`RA0`), Ethernet (`ETH`) and Internet access (`WWW`) separate. Station codes `000`–`002` cover down, connected and connecting. Codes `003`–`007` distinguish join failure, wrong password, unsupported network, missing router and DHCP failure. The setup AP has its own no-link, link and unlink values.

The Rust RPC carries station, AP and failure states but has no independent Internet field. The boot and interface hooks infer station, Internet and Ethernet status from the IPv4 default route. A working LAN route can therefore look like working Internet, and a route change is not the same as an Ethernet cable event. No physical LED color, blink pattern or recovery behavior follows from the protocol table alone. See the [acceptance checklist](C3_STOCK_PARITY.md).

### 2.4 Standby, wake and battery reports

The 2021 parser distinguishes MCU standby (`POW+SAV`), wake (`POW+RES`) and power-off. Its battery handling separates charge-on, charge-off, the low-battery event and the numeric percentage report. The low event is not a measured percentage or cutoff. The [evidence index](C3_STOCK_RE.md#evidence-matrix) separates the 2021 generic prompt request from its EDIFIER-specific sound path.

The Rust panel parser handles power-off, charge changes, low-battery alerts and percent reports. Standby and wake still need a separate comparison against the stock event sequence; the custom idle and wake policy is not proof of stock parity.

---

## 3. Historical stock runtime layout (16 MiB SPI NOR, `/proc/mtd`)

This table is the **2021 runtime layout**, not the partition contents of the
2016 dump above. In particular, the dynamic Kernel/RootFS split and the
end of the firmware partition differ between captures.

| Partition | Offset | Size | Purpose |
| :--- | :--- | :--- | :--- |
| `mtd0` | `0x00000000` | 16 MB | **ALL** (full SPI Flash chip) |
| `mtd1` | `0x00000000` | 192 KB | **Bootloader** (U-Boot) |
| `mtd2` | `0x00030000` | 64 KB | **Config** (NVRAM environment table) |
| `mtd3` | `0x00040000` | 64 KB | **Factory** (EEPROM, Wi-Fi RF calibration, MAC addresses) |
| `mtd4` | `0x00050000` | 2 MB | **bkKernel** (Emergency factory backup kernel 2016) |
| `mtd5` | `0x00250000` | ~1.7 MB | **Kernel** (Primary Linux uImage kernel 2021) |
| `mtd6` | `0x00407302` | ~9.5 MB | **RootFS** (SquashFS 4.0 XZ) |
| `mtd7` | **`0x00250000`** | **11.18 MB** | **Kernel_RootFS** (Target partition for OpenWrt `firmware`) |
| `mtd8` | `0x00d80000` | 512 KB | **user** (JFFS2 writable config partition) |
| `mtd9` | `0x00e00000` | 2 MB | **user2** (JFFS2 vendor certificates & keys) |

> **Note:** the table above is the *stock* layout. Our firmware partition spans
> `0x50000`–`0x1000000`, so `bkKernel`, `user` and `user2` are overwritten on flash.
> `factory` (MAC + Wi-Fi calibration) sits below it and survives. See `docs/FLASHING.md`.
