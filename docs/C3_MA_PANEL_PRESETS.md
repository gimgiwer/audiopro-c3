# C3 panel presets with Music Assistant

**Opt-in candidate, verified only offline.** Defaults are unchanged. Only the optional native Rust daemon understands the new preset selection; neither the C daemon nor the existing live MA build gains new behavior simply by building this source.

## Behavior

- The opt-in `mcud.main.ma_panel_presets` setting selects physical slots (a comma-separated list such as `2,4`; blank is the default). The launch script exports it only in `smarthome`. The Rust daemon additionally requires MA volume ownership and an MCU-confirmed Wi-Fi source (`PLM+000`, not the startup Wi-Fi placeholder or an unconfirmed source hint).
- For an opted-in Wi-Fi slot, the daemon sends one fixed `button c3_preset_N` on its existing LMS connection. No MQTT, local preset handler, extra power command, group action or retry after loss. A press before positive MCU confirmation or LMS player discovery is ignored. Optional/disabled slots, confirmed BT/AUX, standalone, and explicit local/MQTT/ubus invocations keep their legacy paths.
- MA 2.10.16 accepts the four custom tokens only for the explicitly configured direct C3 ID. It looks up the corresponding native MA `preset_N` setting, checks the resolved media is a playlist or radio, and uses the C3 player’s normal MA queue. A successful press starts/replaces that MA queue, including from idle or soft-off. Blank slots don't shift subsequent slots. The normal pre-existing `preset_N.single` does not change and is not used here.
- If Spotify or another live source has an active or paused session, or C3 is a group leader/member, the press is ignored. No source takeover, virtual player, extra stream, new group, change to crossfade/Lossless, or change to source/volume behavior. Hold remains unsaved; MA config can save a playlist URI, not a faithful Connect queue/position snapshot. MA's Spotify provider does not mirror full Soloist queue snapshots; its private last-context memo may refer to a previous session. Do not silently save that or MA's dormant local queue.

For two seconds after the Rust daemon submits an opted-in Wi-Fi preset request, an ordinary **physical** Play/Pause sends one real toggle to MA, even if the last LMS poll still reports stop. This prevents a just-started preset from receiving a redundant cold Play instead of Pause. Before such a request, after expiry or after a source/connection change, the old cold wake/resume behavior remains. MA applies the toggle to the current source, not a future playlist: a press during an unresolved launch is not deferred or guaranteed to pause its eventual output. No automatic retries or new commands on BT/AUX, MQTT or RPC.

The Rust [panel parser](../openwrt/package/utils/mcud/native/src/panel.rs#L481-L494) queues `AXX+KEY+RDY` for a decoded slot 1–4 independently of [preset dispatch](../openwrt/package/utils/mcud/native/src/daemon.rs#L673-L701). The reply can be sent if the route ignores the press or submission fails. It acknowledges the key, not MA acceptance, playback or persistence. In the [2021 factory host](C3_STOCK_RE.md#evidence-matrix), `KEY+RDY` reports the controller’s successful recall result.

The custom path has no per-preset success feedback. Neither the echoed LMS command, a generic playing status nor an uncorrelated Slimproto `STMs` packet proves recall. In the pinned client, a late `STMs` can promote whichever stream is currently buffered. A real result would need both a matching request/queue generation and renderer evidence tied to that generation before changing any physical indicator. No LED semantics are inferred or changed here.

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

## Guarded preset transaction

`patches/music-assistant/c3_preset_install.py` is separate from the offline generator. Its prerequisites are the exact active transport **and** volume fixes for the same target: all three volume modules, their pinned stock backups, the transport's pinned stock backup, and the original CLI. That intentionally rejects a bare stock install, a partial install, source/version drift, a different player, and the overlapping PulseAudio experiment. No speaker firmware or MA settings are touched by this installer.

The transaction locks the package directory with the same lock as the volume installer. It holds no new backup or helper files in the server: `player.py.c3-backup` plus the target deterministically reconstruct the transport-only original. Applying or rolling back stages and atomically renames **only** `player.py`, preserves its owner/mode, then rechecks it and all unchanged files. The check is read-only. Source replacements (other than the add-on itself) must not run concurrently.

From the repo root, after verifying the SSH host key and substituting the exact nonzero unicast direct C3 ID reported by MA:

```sh
python patches/music-assistant/c3_preset_install.py --player-mac "$C3_PLAYER_ID" --check
# Use with playback idle; restart affects all MA clients.
python patches/music-assistant/c3_preset_install.py --player-mac "$C3_PLAYER_ID" --apply --restart
python patches/music-assistant/c3_preset_install.py --player-mac "$C3_PLAYER_ID" --check
# If needed, restore transport-only source without removing the volume fix.
python patches/music-assistant/c3_preset_install.py --player-mac "$C3_PLAYER_ID" --rollback --restart
```

The check prints a verified disk state: `presets` (0) or `transport-only` (1). Read the state line as well as the exit code: SSH/Docker failures may also return nonzero. `--host`/`HA_HOST` and `--container`/`CONTAINER` select the SSH host and container. The host key must already be known and independently verified. Without `--restart` only disk changes; the running process is unchanged. With it, the tool checks the update succeeded before restarting the **same** Docker ID. If the restart fails or times out it exits 3, makes one read-only disk check on that same ID and neither retries the restart nor claims the active code. A stopped container may prevent reading disk. Verify container health and the renderer connection before considering a real rollout complete; even a successful Docker restart is not an audio check.

The old independent transport/volume installers expect the transport-only player SHA. Do not edit their checks, overwrite a venv by hand or mix the PulseAudio buffer experiment into these files. If removing those independent fixes, roll back **presets first**, then volume, then transport. An add-on recreation replaces its installed source; check the new version and restore prerequisites deliberately.

## Reproduce offline

Build native Rust `mcud` with `tools/build_mcud_rust.sh` as usual. With the ROM user-space runtime, run the real MIPS daemon in QEMU using an isolated namespace, a PTY panel and a loopback LMS peer. It checks the fixed wire command, one legacy sink marker when appropriate, no double dispatch, true stock hold feedback, and no playback command while source or target is unconfirmed.

```sh
tools/test_mcud_ma_panel_wire.sh /path/to/rom-runtime /path/to/rust-mcud > wire.json
MA_FIXTURE=/path/to/stock-site-packages C3_PRESET_WIRE="$PWD/wire.json" \
  python -m pytest -q patches/music-assistant
```

The Python suite feeds the captured wire command to the **exact** aioslimproto Telnet parser, candidate player callback and MA queue entry point with the real re-entrant playback locks. The renderer and source ownership are mocked: there is no actual Spotify session, physical wake or listening test. For a minimal MA fixture, `MA_QUEUE_FIXTURE` may separately point at the root containing exact 2.10.16 `music_assistant/controllers/player_queues/{controller,helpers}.py`. Tests never fetch packages or contact a real service. `test_c3_preset_install.py` invokes the public entry point only with a fake SSH executable and disposable package files; it simulates partial staging, source drift, and Docker restart failure. Without `C3_PRESET_WIRE`, the three QEMU-to-MA replay cases skip.

References: [MA native queues](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/controllers/player_queues/controller.py), [MA player config](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/controllers/config/players.py), [MA Spotify provider](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/providers/spotify_connect/provider.py), [Soloist state API](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api).
