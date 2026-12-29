# Music Assistant & Spotify Connect Integration

The C3 plays audio over Slimproto. Its panel sends transport commands over the LMS CLI. Spotify Connect owns its playback session, so pausing only the local renderer does not pause Spotify.

## Volume and Spotify timing on Music Assistant 2.11.2 and 2.11.3

The [C3 patch](../patches/music-assistant/c3_volume_2_11_2.patch) routes C3 LMS volume writes through the player controller and prevents concurrent Spotify and panel updates from taking the volume locks in opposite orders. It also suppresses late Soloist echoes during rapid changes. Use it with `sync_spotify` for direct C3 sessions.

On connection, Music Assistant sends the speaker volume to Spotify and accepts the acknowledgment even if the C3 stream has yet to open. Once the stream opens and Soloist has confirmed the level, the phone can lower it or set it to zero during the first three seconds. The startup guard still ignores increases during those three seconds to prevent a reconnect at full volume. Reports after a direct C3 session disconnects cannot change the speaker level. Group sessions retain the original guard.

If Soloist exits while the direct C3 stream is open, MA pauses that source. This lets Spotify resume with a fresh stream even though the old capture FIFO stays open.

Keep [the installer](../patches/music-assistant/c3_volume_2_11_2.py) beside its `.patch` file and run it with Python from the MA environment. Pass the configured C3 Slimproto MAC address as `--player-id`; the installer substitutes it for the public example ID. `--root` can select an offline `site-packages` directory containing the MA package metadata.

```sh
python c3_volume_2_11_2.py --check --player-id 02:00:00:00:00:57
python c3_volume_2_11_2.py --apply --player-id 02:00:00:00:00:57
python c3_volume_2_11_2.py --rollback --player-id 02:00:00:00:00:57
```

The check returns 0 for the current patch, 1 for the stock sources or the previous C3 patch, and 2 for an unsupported version, changed source, invalid ID or unknown partial installation. It verifies the MA version and all four source hashes before applying changes. Apply keeps one stock copy per module, preserves permissions and restores replaced modules if a write fails. Rollback accepts a known partial installation and can recover the verified stock source from the exact patch when an earlier installation has no backup. Check and apply refuse a different configured player ID on an already patched installation.

The tool checks files on disk and does not restart MA. When playback is idle, restart Music Assistant once after the complete replacement or rollback. Home Assistant add-on updates recreate the container and remove the patch. Reapply it on a supported version after an update. The guidance below for 2.10.16 uses a separate installer.

If the installer stops during replacement, rerun `--check`. With all stock backups present and verified, an exact partial installation returns `1` and `--apply` completes it. Other partial installations without the full backup set still require `--rollback` before `--apply`. The older three-module patch can still be upgraded directly.

```sh
MA_2112_FIXTURE=/path/to/2.11.2/site-packages MA_2113_FIXTURE=/path/to/2.11.3/site-packages python -m pytest -q patches/music-assistant/test_c3_volume_2_11_2.py patches/music-assistant/test_c3_volume_2112_install.py
```

A direct C3 Spotify session older than 500 ms waits 150 ms for a stable playback event. Transfers, new sessions and other players keep the 500 ms guard. A disconnected C3 session cannot fire a pending start. The [live-edge audit](../patches/music-assistant/c3_live_edge_2112.md) describes the measurement boundaries.

For the direct C3 Spotify Connect target, the installer requests 280 ms and limits the capture FIFO to 8 KiB on 2.11.3. It upgrades the earlier 16 KiB configuration in place. On 2.11.2 it requests 900 ms. PulseAudio negotiates the playback queue and prebuffering. These settings apply to Soloist on the server. Measure the actual queue during playback to assess the server delay.

On 2.11.3, MA allows FFmpeg 450 ms of initial read-ahead when the direct C3 source reports an active session in the buffering state at stream resolution. An already playing source keeps the full 500 ms. See [C3 queue measurements](SPOTIFY_CONNECT_TIMING.md).

## Restore the panel buttons

Music Assistant 2.10.16 with aioslimproto 3.2.3 forwards unhandled CLI buttons to Squeezelite. The stock handler ignores play and pause. It checks for a local queue before handling track changes. The C3 patch routes those five commands to the player controller before that check, only for `02:00:00:00:00:57`.

From the repository root, run `patches/music-assistant/c3_transport.sh --check`. The default SSH alias is `ha`; override it with `HA_HOST`. A patched file returns 0, the known stock file returns 1, and an unknown build or changed file returns 2. The check reads files on disk, not the running process.

- When playback is idle, `patches/music-assistant/c3_transport.sh --apply --restart` backs up the stock player module, replaces it and restarts only the Music Assistant container. This interrupts all MA clients.
- To restore the original module, run `patches/music-assistant/c3_transport.sh --rollback --restart`.
- After an add-on update or container recreation, run the check again. The patch and backup live in that container. Review a new release before changing the version or hash checks.

Do not combine this with the older `apply_ma_patches.sh` bundle. That also changes volume and buffering for other players. Do not mirror button events in a Home Assistant automation: a second toggle can undo the first.

## Sync the panel volume and Spotify slider

Use the C3-specific volume bridge only on the exact Music Assistant **2.10.16** / aioslimproto **3.2.3** build, after the above C3 transport patch. Keep the existing direct C3 Spotify Connect player and its `sync_spotify` mode. On this release the stock LMS mixer writes to Squeezelite without notifying the active Spotify source. The bridge sends C3 numeric `mixer volume` writes through the native Music Assistant player controller instead. Spotify slider updates use the same path. Queries, mute, transport and other players keep their original handling.

The bridge ignores delayed acknowledgements so a rapid 52 → 54 panel change cannot bounce back to 52. Soloist does not provide event provenance: if the phone selects the exact value of a still-pending echo within 400 ms, it is indistinguishable from that echo. The bridge also avoids a lock inversion between simultaneous phone and panel requests. This does not change PulseAudio gain, timing, Lossless quality, crossfade, volume limits or the hardware volume curve. It creates no playback stream, sync group, dummy player or MQTT dependency.

```sh
patches/music-assistant/c3_volume.sh --check
# With MA idle, apply the three guarded updates and restart just MA.
patches/music-assistant/c3_volume.sh --apply --restart
patches/music-assistant/c3_volume.sh --check
# If needed, restore the three stock modules and restart just MA.
patches/music-assistant/c3_volume.sh --rollback --restart
```

The wrapper defaults to SSH alias `ha` and container `app_d5369777_music_assistant`; override with `HA_HOST` or `CONTAINER`. The SSH host key must already be independently verified and present in `known_hosts`. Read the check output: 0 with three `patched:` lines means the candidate is present on disk, 1 with three `stock:` lines means the verified baseline, and 2 means an installer guard refused. An SSH or Docker error is not proof of any of these states. Patching/restoring files without `--restart` alone does not reload the running application.

The installer verifies the versions, the CLI and transport SHA-256 digests, and all three source/backup files before changing code. It restarts only the same Docker ID and only after a successful action. A restart interrupts all MA clients. Add-on replacement discards in-container patches and backups. Recheck after replacement instead of bypassing a source or version guard. **Do not combine this bridge with the legacy patch bundle or a PulseAudio latency experiment**, because they touch overlapping modules. Roll the volume bridge back before rolling back the transport patch.

Offline tests require Python 3.12+ and pytest, but not Docker, SSH access, playback or Spotify credentials. Set `MA_FIXTURE` to an offline copy of the exact *stock* package directory containing `music_assistant/` and `aioslimproto/`. The suite reads only the needed source files, generates the transport fixture in a temp directory, and builds the volume candidate from verified stock modules. Without `MA_FIXTURE` the source-dependent tests skip and the standalone SSH wrapper test still runs.

```sh
MA_FIXTURE=/path/to/stock/site-packages python -m pytest -q patches/music-assistant
```

## Match the Home Assistant child

Use the native [Music Assistant integration](https://www.home-assistant.io/integrations/music_assistant/) and its Squeezelite player entity by default. This needs no MQTT broker for playback or volume. The legacy universal package is optional and is only useful for installations that have separate hardware telemetry. Use the enabled Music Assistant entity for the speaker, not the universal card or an old disabled entity. For a different child ID, run `homeassistant/render_c3.sh media_player.your_child > /path/to/staging/audiopro_c3.yaml`. Compare that file with the installed package before replacing it. Run the HA configuration check before `universal.reload`. The volume slider uses the MA child when hardware volume is unavailable over MQTT. Hardware mute, source status, and power-off still rely on MQTT. Reload `template` as well as `universal` when updating the volume sensor.

## Check the audio source

The Music Assistant Spotify Connect provider defaults to requesting Lossless in 2.10.16. That setting is a quality ceiling. The decoded PCM format does not identify the bitrate or codec Spotify supplied for a track. Check the active device and track in Spotify. Volume processing, EQ and resampling can change samples even with a lossless source.

---

## 1. Architecture Overview

```
                      +---------------------------------------+
                      |       Music Assistant Server          |
                      |                                       |
                      |  +---------------------------------+  |
                      |  |     spotify_connect provider    |  |
                      |  |     (Spotify Soloist eSDK)      |  |
                      |  +---------------------------------+  |
                      |                  |                    |
                      |                  v                    |
                      |  +---------------------------------+  |
                      |  | Player Queue (02:00:00:00:00:57)|  |
                      |  | volume_normalization: disabled  |  |
                      |  +---------------------------------+  |
                      |                  |                    |
                      |                  v (Slimproto :3483)  |
                      +------------------|--------------------+
                                         |
                       Wi-Fi (10.77.0.13)| LMS CLI (:9090)
                                         v
                      +---------------------------------------+
                      |         Audio Pro C3 Speaker          |
                      |                                       |
                      |  +-------------+     +-------------+  |
                      |  | squeezelite |     |    mcud     |  |
                      |  +-------------+     +-------------+  |
                      |         |                   ^         |
                      |         v                   | UART    |
                      |  ALSA (squeeze_in)          v         |
                      |  [Slimproto 0dB]     STM8S Secondary  |
                      |  [Master 0dB]        Microcontroller  |
                      |         |            (Keys / Battery) |
                      |         v                             |
                      |  TI PCM5102A DAC (I2S Master 64fs)    |
                      |         |                             |
                      |         v                             |
                      |  TI TPA3116D2 Class-D Amplifier       |
                      +---------------------------------------+
```

---

## 2. Audio Path & Headroom Configuration

By default, Music Assistant applies EBU R128 (-14.0 LUFS) volume normalization, and Spotify Connect applies internal loudness normalization. For modern masters (-7 to -9 LUFS), this cuts peak output by **7 to 10 dB** (over 50% perceived acoustic power loss).

To achieve 100% full hardware output power at 0 dBFS peak on the TI TPA3116D2 amplifier:

### 2.1. Player Queue Settings
In `/data/settings.json` (or via Web UI -> Players -> Audio Pro C3 -> Queue Settings):
```json
{
  "player_queues": {
    "02:00:00:00:00:57": {
      "values": {
        "volume_normalization": "disabled"
      }
    }
  }
}
```
*Disabling `volume_normalization` prevents ffmpeg `loudnorm` and `volume=-XdB` filters from attenuating the stream.*

### 2.2. Spotify Connect Settings
In `/data/settings.json` (or Web UI -> Settings -> Providers -> Spotify Connect):
```json
{
  "providers": {
    "spotify_connect": {
      "values": {
        "volume_mode": "sync_spotify",
        "loudness_normalization": false
      }
    }
  }
}
```
- **`volume_mode: "sync_spotify"`**: Allows volume adjustment from the official Spotify app while applying reciprocal Pulse capture gain to counter Spotify’s volume scaling. The C3 volume bridge does not change this gain calculation.
  *(Note: Do NOT use `player_only` mode, as `player_only` intentionally rejects any Spotify app slider movement and forces it back to 100%).*
- **`loudness_normalization: false`**: Turns off Soloist loudness normalization.
