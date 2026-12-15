# C3 panel presets with Music Assistant

**Offline prototype.** Defaults are unchanged. Only the optional native Rust daemon understands the new preset selection; neither the C daemon nor the existing live MA build gains new behavior simply by installing this source.

## Behavior

- The opt-in `mcud.main.ma_panel_presets` setting selects physical slots (a comma-separated list such as `2,4`; blank is the default). The launch script exports it only in `smarthome`. The Rust daemon additionally requires MA volume ownership and an MCU-confirmed Wi-Fi source (`PLM+000`, not the startup Wi-Fi placeholder or an unconfirmed source hint).
- For an opted-in Wi-Fi slot, the daemon sends one fixed `button c3_preset_N` on its existing LMS connection. No MQTT, local preset handler, extra power command, group action or retry after loss. A press before positive MCU confirmation or LMS player discovery is ignored. Optional/disabled slots, confirmed BT/AUX, standalone, and explicit local/MQTT/ubus invocations keep their legacy paths. The MCU acknowledges key receipt only; it does not claim that a track started.
- MA 2.10.16 accepts the four custom tokens only for the explicitly configured direct C3 ID. It looks up the corresponding native MA `preset_N` setting, checks the resolved media is a playlist or radio, and uses the C3 player’s normal MA queue. A successful press starts/replaces that MA queue, including from idle or soft-off. Blank slots don't shift subsequent slots. The normal pre-existing `preset_N.single` does not change and is not used here.
- If Spotify or another live source has an active or paused session, or C3 is a group leader/member, the press is ignored. No source takeover, virtual player, extra stream, new group, change to crossfade/Lossless, or change to source/volume behavior. Hold remains unsaved; MA config can save a playlist URI, not a faithful Connect queue/position snapshot. MA's Spotify provider does not mirror full Soloist queue snapshots; its private last-context memo may refer to a previous session. Do not silently save that or MA's dormant local queue.

## Exact source combination

Pin MA **2.10.16** and aioslimproto **3.2.3**, and keep their original and current verified backups. The offline generator requires an explicit `--player-mac` with the exact ID returned by MA for the direct speaker (use its original case). It verifies the pristine stock SHA and reconstructs the transport-only baseline for that address, accepting an existing transport file only if it matches byte-for-byte. The input files are read-only and the output must not already exist. For example, using a synthetic locally administered fixture address:

```sh
python patches/music-assistant/c3_preset_candidate.py \
  --player-mac 02:00:00:00:00:42 stock-player.py transport-player.py candidate-player.py
```

The example requires a matching transport-only source fixture. The generator prints both SHA-256 digests. The same pristine stock file, transport template and player ID always generate the same baseline and candidate. The target is embedded in the resulting source, so **a real installation with a different address has different hashes from this example**. Keep device-specific generated artifacts private. Unit tests derive the synthetic transport baseline locally; neither the example nor suite needs a real player.

| Source module | Expected input | Prototype |
|---|---|---|
| `aioslimproto/cli.py` | `7423d388054efee35191f9a815d9c5453a14536f4e5860e579d774ae3d988f8c` | unchanged |
| `squeezelite/player.py` | exact existing transport-only source for the configured ID | extended with that ID's preset route |
| `squeezelite/provider.py` | verified installed volume-bridge source | unchanged |
| `spotify_connect/provider.py` | verified installed volume-bridge source | unchanged |
| `spotify_connect/soloist/backend.py` | verified installed volume-bridge source | unchanged |

The current transport and volume installers deliberately reject the new player hash. **Do not edit their checks, overwrite a live venv, or mix the PulseAudio buffer experiment into these files.** Release requires a separate reviewed, version-pinned transaction that checks the full matrix and unchanged backups, stages the new player file and verifies that the volume source is untouched, and supplies its own check/apply/rollback. Rollback must first restore the transport-only SHA for that ID so existing volume and transport tools recognize their baselines again. Only then may those independent fixes be rolled back, volume first. The prototype is a local generator, not that installer.

## Reproduce offline

Build native Rust `mcud` with `tools/build_mcud_rust.sh` as usual. With the ROM user-space runtime, run the real MIPS daemon in QEMU using an isolated namespace, a PTY panel and a loopback LMS peer. It checks the fixed wire command, one legacy sink marker when appropriate, no double dispatch, true stock hold feedback, and no playback command while source or target is unconfirmed.

```sh
tools/test_mcud_ma_panel_wire.sh /path/to/rom-runtime /path/to/rust-mcud > wire.json
MA_FIXTURE=/path/to/stock-site-packages C3_PRESET_WIRE="$PWD/wire.json" \
  python -m pytest -q patches/music-assistant
```

The Python suite feeds the captured wire command to the **exact** aioslimproto Telnet parser, candidate player callback and MA queue entry point with the real re-entrant playback locks. The renderer and source ownership are mocked: there is no actual Spotify session, physical wake or listening test. For a minimal MA fixture, `MA_QUEUE_FIXTURE` may separately point at the root containing exact 2.10.16 `music_assistant/controllers/player_queues/{controller,helpers}.py`. Tests never fetch packages or contact a service. Without `C3_PRESET_WIRE`, the three QEMU-to-MA replay cases skip.

References: [MA native queues](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/controllers/player_queues/controller.py), [MA player config](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/controllers/config/players.py), [MA Spotify provider](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/providers/spotify_connect/provider.py), [Soloist state API](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api).
