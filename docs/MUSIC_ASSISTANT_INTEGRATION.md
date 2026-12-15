# Music Assistant & Spotify Connect Integration

The C3 plays audio over Slimproto. Its panel sends transport commands over the LMS CLI. Spotify Connect owns its playback session, so pausing only the local renderer does not pause Spotify.

## Restore the panel buttons

Music Assistant 2.10.16 with aioslimproto 3.2.3 forwards unhandled CLI buttons to Squeezelite. The stock handler ignores play and pause. It checks for a local queue before handling track changes. The C3 patch routes those five commands to the player controller before that check, only for `02:00:00:00:00:57`.

From the repository root, run `patches/music-assistant/c3_transport.sh --check`. The default SSH alias is `ha`; override it with `HA_HOST`. A patched file returns 0, the known stock file returns 1, and an unknown build or changed file returns 2. The check reads files on disk, not the running process.

- When playback is idle, `patches/music-assistant/c3_transport.sh --apply --restart` backs up the stock player module, replaces it and restarts only the Music Assistant container. This interrupts all MA clients.
- To restore the original module, run `patches/music-assistant/c3_transport.sh --rollback --restart`.
- After an add-on update or container recreation, run the check again. The patch and backup live in that container. Review a new release before changing the version or hash checks.

Do not combine this with the older `apply_ma_patches.sh` bundle. That also changes volume and buffering for other players. Do not mirror button events in a Home Assistant automation: a second toggle can undo the first.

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
- **`volume_mode: "sync_spotify"`**: Allows volume adjustment from the official Spotify app while keeping Pulse capture sink gain at unity gain (`10000 / volume` reciprocal) so the audio pipe always carries uncompressed audio.
  *(Note: Do NOT use `player_only` mode, as `player_only` intentionally rejects any Spotify app slider movement and forces it back to 100%).*
- **`loudness_normalization: false`**: Disables dynamic range compression in the Soloist eSDK.

---

## 3. Bidirectional Volume Synchronization

When volume is adjusted using physical hardware buttons on the speaker's top panel, `mcud` sends `mixer volume %+2` via LMS CLI (:9090) to Music Assistant.

To forward this player volume change back to the Spotify app slider, Music Assistant requires the `EventType.PLAYER_UPDATED` event handler in `provider.py`:

```diff
--- a/music_assistant/providers/spotify_connect/provider.py
+++ b/music_assistant/providers/spotify_connect/provider.py
@@ -628,6 +628,15 @@ class SpotifyConnectProvider(PluginProvider):
                     self._clear_active_player(daemon)
                     await self._stop_daemon(daemon)
             return
+        if event.event == EventType.PLAYER_UPDATED and event.object_id:
+            if daemon := self._daemons.get(event.object_id):
+                player = self.mass.players.get_player(event.object_id)
+                if player and player.state.volume_level is not None:
+                    if daemon.last_volume_sent != player.state.volume_level:
+                        self.mass.create_task(
+                            self._sync_player_volume_to_spotify(daemon, event.object_id)
+                        )
+            return
         if event.event == EventType.PLAYER_ADDED and event.object_id:
             # a re-registered player earns a permanently failed daemon a fresh start
             self._failed_player_ids.discard(event.object_id)
```

The patch is provided in `patches/music-assistant/spotify_connect_bidirectional_volume.patch`.
