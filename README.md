# OpenWrt firmware for the Audio Pro Addon C3

Open replacement firmware for the **Audio Pro Addon C3** wireless speaker
(Linkplay A28 V01 module, MediaTek **MT7628AN**, 64 MB DDR2, 16 MB SPI NOR),
built on **OpenWrt 23.05.5** with **Linux 5.15.167**.

The stock firmware runs vendor Linux 3.10 on the Linkplay module. This project replaces that Linux host stack with OpenWrt, an ASoC I²S driver, GDMA, an open front-panel daemon and separate network renderers. The STM8 keeps its factory firmware.

The [stock reverse-engineering index](docs/C3_STOCK_RE.md) maps host findings to their sources, distinguishes bench results from cabinet behavior, and gives read-only reproduction commands.

```sh
git clone https://github.com/gimgiwer/audiopro-c3
cd audiopro-c3
./build.sh
```

Read [docs/FLASHING.md](docs/FLASHING.md) before writing anything to flash — the
layout reclaims the vendor `user`/`user2` regions (the MAC address is preserved).

## What actually runs

Verified on a running unit, not aspirational:

| service | what it does |
| --- | --- |
| `librespot` | Spotify Connect, patched for fixed-point Vorbis (see below) |
| `shairport-sync` | AirPlay 1 |
| `squeezelite` | slimproto, so Music Assistant and LMS see the speaker as a player |
| `mcud` | front-panel MCU over UART: buttons, LEDs, battery, charge state; MQTT bridge and Music Assistant volume/transport over the LMS CLI |
| `uhttpd` + Lua | web UI and JSON API on `/api` |
| `avahi` | mDNS, so the speaker is `audiopro.local` |
| `chronyd` | the clock — there is no RTC on this board, so it starts wrong every boot |
| `dnsmasq` | DHCP for the setup access point |

`librespot`, `shairport-sync` and `avahi` are the `standalone` half of the service
profile below; `smarthome` mode stops them.

`asound.conf` also declares `Music`, `TTS`, `Alarm` and `Timer` inputs with faders
of their own. Nothing in the image plays through them by itself — they are for
`ha_ducking.sh`, `smart_alarm.sh` and whatever else you point at them.

## Audio path

```
service -> softvol (per input) -> softvol "Master" -> dmix -> hw:0,0
        -> ralink-i2s (master) -> GDMA -> PCM5102A DAC
```

* The I²S path uses a 44.1 kHz dmix buffer of 6144 frames in six 1024-frame periods. This is roughly 139 ms of buffer capacity. The playback delay also depends on the source and network path.
* `Master` spans −40 to 0 dB over 1001 steps, with digital silence at zero.
* The eight per-input controls (`Spotify`, `AirPlay`, `Squeeze`, `Slimproto`,
  `Music`, `TTS`, `Alarm`, `Timer`) sit in front of it and are what you duck for
  notifications. `Slimproto` is the one Music Assistant moves; it spans −23…0 dB
  because squeezelite has no dB info on a softvol and falls back to a linear map.
* The DAC is a PCM5102A with no control bus — `/sys/bus/i2c/devices/` is empty.
  Everything is set by the I2S clock alone. Register-level detail and a live dump:
  [docs/I2S_HARDWARE_REGISTERS.md](docs/I2S_HARDWARE_REGISTERS.md).

## The kernel patches that matter

`patches/` is the part that makes audio work at all. The device tree alone is not
enough.

**`835-asoc-add-mt7620-support.patch`** — ASoC I2S driver for the MT7620/MT7628
family, plus three fixes found on this hardware:

* `CFG0` bit 28 byte-swaps every sample. Upstream set it whenever the SoC
  *advertised* big-endian capability, which shredded little-endian PCM into
  full-scale white noise. It is now gated on the runtime format actually being
  big-endian.
* `CFG0` bit 16 must be set or BCLK never paces the FIFO.
* The TX FIFO is flushed on `TRIGGER_START` to clear a leftover underrun.
* `DIVINT` lives at offset `0x24`, not `0x1c`.

**`836-drivers-staging-ralink-gdma-fixes.patch`** — two hangs in the GDMA driver:

* `terminate_all()` used to spin until the channel drained. ALSA calls it from
  `snd_pcm_drop()` with interrupts off, so jiffies never advance, the timeout can
  never fire, and the box wedges hard on every abrupt stop. It now kills the
  channel directly.
* Aborting a channel leaked the driver's in-flight counter. After two aborts the
  tasklet's two-transfer limit stayed blocked and DMA stopped silently.

**`837-drivers-staging-ralink-gdma-period-residue.patch`** — keeps the cyclic
DMA residue at the period that just completed before notifying ALSA. The old
order reported the next period during the callback, producing a one-period
position jump and duplicate or missing PCM period notifications at ring wrap.

## librespot with a fixed-point decoder

The 24KEc core has **no FPU**. Upstream librespot decodes Vorbis with symphonia,
in floating point, which the kernel has to emulate — it eats most of the CPU and
starves the ALSA writer, which you hear as a stutter every second or so. Stock
firmware used Tremor, the integer-only Vorbis decoder, for exactly this reason.

`patches/librespot/0001-tremor-fixed-point-vorbis-decoder.patch` adds a
`tremor-decoder` feature (C shim + decoder + build glue) on top of upstream
`9c7d756`. Build it with:

```sh
scripts/build_librespot.sh ./openwrt-src
```

`files/usr/bin/librespot` in this repo is that binary, prebuilt. It is dynamically
linked against the musl and ALSA libraries in the image.

## Layout

```
build.sh                     clone OpenWrt, graft this on, build
scripts/install_to_openwrt.sh   graft onto an existing OpenWrt tree
scripts/build_librespot.sh      cross-build librespot with Tremor
patches/                     kernel patches (I2S + GDMA)
patches/librespot/           the Tremor port and the volume law
patches/alsa-lib/            softvol dither and gain ramp
dts/                         device tree
image/audiopro_c3.mk         device profile, appended to mt76x8.mk
config/audiopro_c3.diffconfig   config seed for `make defconfig`
openwrt/package/utils/mcud/  the MCU daemon package
files/                       root overlay, exactly what ships in the image
homeassistant/               the HA package for the media card
docs/                        hardware notes, flashing, network, porting
src/ services/ tools/        standalone RE and bring-up utilities
```

## Networking

HTTP and HTTPS are both served, over IPv4 and IPv6, so you can pick. Verified
against a running unit:

| | HTTP | HTTPS |
| --- | --- | --- |
| IPv4 | 200 | 200 |
| IPv6 | 200 | 200 |
| `audiopro.local` | 200 | 200 |

TLS is mbedtls with a self-signed **EC P-256** certificate generated by `px5g` on
first boot into `/etc/`, so no private key ships in this repo. EC matters here:
with an RSA-2048 cert the handshake took **1.25 s** on this CPU; with P-256 it is
**0.36 s**, and the ECDHE-ECDSA ciphersuites can finally be negotiated.

There is no firewall in this image (`firewall4` and the nftables kmods are
deselected in the config seed) because the speaker sits on a LAN and every
removed package is flash and RAM back. Re-select `firewall4` in the config if you
want it.

## Configuration

`files/` ships neutral defaults, no personal data: empty Wi-Fi STA SSID, setup AP
`AudioPro-C3-Setup` / `setup12345`, `UTC`, hostname `audiopro`, no MAC addresses.
Set your own network from the web UI or `uci`.

### Service profile

Select the audio services with the profile setting:

```sh
uci set profile.main.auto='0'
uci set profile.main.mode='smarthome'    # or 'standalone'
uci commit profile
/etc/init.d/profile restart
```

`standalone` runs Spotify Connect, AirPlay and UPnP/DLNA locally and stops Squeezelite. `smarthome` runs Squeezelite for Music Assistant and disables the services listed in `/etc/config/profile`, including the local receivers, D-Bus and Avahi. The boot script disables the alternate renderer before audio services start. A manual switch stops the old renderer before starting the new one.

Set `profile.main.auto='1'`, commit the setting and restart `profile` to let the speaker switch on its own. With a fixed Squeezelite server configured, Auto checks the Slimproto TCP port as well as the Music Assistant CLI response. The speaker starts in Smart Home, falls back to Standalone after 120 seconds of failed checks and returns after 60 seconds of successful checks. The switch waits for idle Wi-Fi playback. It updates the running configuration in RAM and leaves auxiliary services, such as the web UI and cron, disabled in the fallback.

In Smart Home, Music Assistant owns the Wi-Fi volume even while idle. With the Rust daemon and `librespot.main.mixer=c3`, Standalone Spotify uses the same Master volume as the panel and local controls. AirPlay retains separate sender volume control. The Rust daemon uses the same 0–100 scale and key step in both profiles. AirPlay discovery and `audiopro.local` require Avahi. At profile transitions, the daemon preserves the last logical volume and waits for Music Assistant to report that volume before applying unity output gain. A charge or standby indication is reliable only after the MCU reports its state.

### Home Assistant

`mcud` publishes MQTT discovery on its own (volume, mute, input, transport, sleep
timer, restart, power off), but MQTT discovery has no `media_player` platform, so
artwork, title and transport have to come from the Music Assistant player.
`homeassistant/audiopro_c3.yaml` fuses the two into one card: drop it in
`/config/packages/`, add

```yaml
homeassistant:
  packages: !include_dir_named packages
```

to `configuration.yaml`, then restart core: `reload_all` only reloads integrations
that are already loaded, so a config that never had `template` or `universal` in it
needs the restart once, and every later edit is a plain `universal.reload`.

Two things the card expects. Music Assistant takes `media_player.audio_pro_c3` for
its own player, which is the id the card wants for itself, so rename MA's to
`media_player.audio_pro_c3_ma` first. And the broker has to let the speaker in — the
Mosquitto add-on authenticates against Home Assistant users, so put mcud's
`mqtt_user` / `mqtt_password` in the add-on's own `logins:` list rather than creating
an HA account that could also log into the UI.

TTS and notifications can go at `media_player.audio_pro_c3` like any other player,
but `announce: true` does not survive the hop — `universal` forwards content type and
id and drops the rest — so a prompt that has to duck the music and hand the queue
back afterwards needs `music_assistant.play_announcement` on
`media_player.audio_pro_c3_ma`.

Do not add automations that mirror volume between the two sides or bridge the
play/pause button — the speaker already owns both, and a second writer stacks the
faders or double-toggles the press.

### Clock

There is no RTC. Every boot starts on whatever `sysfixtime` guesses from the newest
file on flash, and chronyd steps the clock forward once the network is up — which is
why nothing in `mcud` measures time with the wall clock; every deadline in it is
`CLOCK_MONOTONIC`. Servers live in `/etc/config/chrony`.

### Power and battery

Unplug the charger and the MCU cuts the board's rail about **19 minutes** later,
whatever the host does. Measured end to end: `MCU+BAT+OFF` at 19:27:07, the 60 s
keepalive firing the whole time, pack at 100 %, board dead at 19:46:25. Faking a
playing track the way stock does (`PLY+PLA` plus an advancing position/duration
pair) did not hold it either, so that code is gone. Real playback does look like it
keeps the rail up, on stock as well as here, but that is an observation and not a
measurement. On AC the charger holds the rails and none of this applies.

The keepalive (`mcu_keepalive_sec`, default 60 s) is still worth sending, because
the MCU polls the host on its own ~20 minute timer and answering that poll is
already too late. It goes out only while a default route exists — with no uplink
there is nothing to stay awake for — and `auto_sleep_min`, `sleep_on_no_network`,
`sleep_in_aux` and `sleep_in_bt` in `/etc/config/mcud` are the policy on top of it.
`ubus call mcud status` prints which mode is in force.

## Status and honesty

This is a hobbyist port of a speaker with no public documentation, so it is worth
being blunt about what is and is not established. `docs/` was written across
several passes and earlier revisions contained claims that later turned out to be
untrue; those have been corrected in place rather than quietly deleted, and
`docs/I2S_HARDWARE_REGISTERS.md` documents which ones and why. If you find
something in here that disagrees with your hardware, trust your hardware.

Known open items: the meaning of `CFG0` bit 16 is established empirically but not
from documentation; the front-panel MCU re-runs its init poll on a ~20 minute timer
for reasons that are not yet understood; and line-in is switched but silent, which
is the next paragraph.

The input selector itself is no longer a guess. `AXX+PLM+nnn` is stock's
source-mode channel — `000` Wi-Fi, `005` line-in, `006` Bluetooth, and eleven more
codes this cabinet has no jack for — so `mcud` now answers `MCU+PLM+GET` with the
current source and announces every switch, and the front-panel source key arrives
as `MCU+PLM+nnn` and lands on the right label. What is missing is the audio: stock
routed line-in with `MCU+BYP+001` → `ioctl(/dev/i2s_config, 0x2005)`, an I2S
loopback in the vendor driver. Our driver now exposes that bit as an ALSA switch,
`I2S External Loopback` on card 0 — it sets `CFG1` bit 30 (`EXTLBK`) and `CFG0`
bit 20 (`RX_EN`) together and reapplies them on every stream start, which the
register dumps confirm. Whether anything is audible is a separate question: the RX
FIFO counters never move, and nothing says the carrier board has an ADC on I2S SDI
at all. See
[docs/STOCK_FIRMWARE_ANALYSIS.md](docs/STOCK_FIRMWARE_ANALYSIS.md).

## License

Original code, scripts, and documentation by the project author are licensed under the GNU General Public License v3.0 or later ([LICENSE](LICENSE)). Alternative or commercial licensing terms are available upon request for portions owned by the project author. Please contact [gimgiwer](https://github.com/gimgiwer). Kernel and OpenWrt patches, device tree sources (`dts/`), and patches against third-party projects (`patches/`) remain under their respective upstream licenses (including `GPL-2.0-only` / `GPL-2.0-or-later` for Linux and OpenWrt components).
