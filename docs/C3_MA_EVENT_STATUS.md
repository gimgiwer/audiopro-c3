# C3 event-driven status candidate

Offline candidate for **Music Assistant 2.10.16 and aioslimproto 3.2.3**, default off, with no software deployed. The exact upstream Telnet handler has no `listen` command. It echoes an unknown `listen 1` once and never streams status. Its event bridge targets CometD clients instead, with periodic refresh on that different transport. Opening a second connection or turning on stock `listen 1` would therefore not replace the C3's polls.

This change adds one narrow provider hook on the existing LMS TCP control socket. It composes with the pinned C3 volume and palette handlers and forwards all unrelated commands normally. It does not modify Squeezelite, Spotify, DSP, Home Assistant, palette semantics, or the upstream CLI package. The optional selector is `.c3-status-player` in MA's existing storage directory, a singly linked private 0600 regular file owned by the MA user, containing **one explicit lowercase unicast colon-form MAC and LF only**. The parent must be MA-owned and not group/world writable. No selector means disabled. A deliberate provider initialization is required to change this selection. The matching Rust opt-in must be used at the same time; do not activate either side alone.

The feed admits only the selected enabled direct player from this actual Squeezelite provider, and only while its current SlimClient is connected from the same IP as the subscriber's TCP peer. Other IDs, JSON/CometD, group/protocol mirror metadata and unrelated MA events cannot leak other-player media through this feed. This is a local peer restriction, not cryptographic authentication or a replacement for the existing LMS LAN trust model. Grouped C3 mode and volume still describe the C3 renderer; media fields are cleared when the canonical source is another player.

## Exact TCP contract

- `<mac> c3listen1 ?` subscribes once; the legacy parser echoes `<quoted-mac> c3listen1 ok` first. Unauthorized, unsupported player, or duplicate on the same connection returns `x`, or stock may echo `?`. Only an exact `ok` followed by a valid first snapshot is a successful feed. Use a new socket and rediscover C3 after EOF. Do not silently restore periodic polling in opt-in mode.
- `<mac> c3status1 ?` is an explicit one-shot resnapshot on the authorized feed, for example after AUX/BT returns to confirmed Wi-Fi. Its ACK is similarly `<quoted-mac> c3status1 ok`. It is not a timer or used on every UI event.
- `<quoted-mac> c3state1 <seq> <quoted key:value fields>`, LF-terminated, always carries eight fields in this order: `player_connected`, `power`, `mode`, `mixer volume`, `title`, `artist`, `album`, `artwork_url`. Quote each entire key/value as standard URL-percent-encoded UTF-8 (`title%3A` is an explicit empty title). `mode` is `play`, `pause`, or `stop` (buffering maps to play), power 0 or 1 or empty, and volume 0–100 or empty. Zero is not unknown. Unknown/empty and missing metadata are cleared, not retained as a stale old snapshot. The first sequence is 0; later generations increment modulo unsigned 32 bits on this socket only.
- Only `c3state1` snapshots are authoritative in event mode. An old status or mixer echo must not overwrite final canonical volume. MA's native `PlayerState` event subscription re-reads only the selected current authoritative state, never applying an older event's embedded data. Two changes in the same event-loop turn may coalesce to the latest state. MA's live-source metadata update emits a state change even if the PCM queue, current source ID or LMS cache did not change. There is no timer, heartbeat, or periodic state request. Loss of the authorized renderer sends terminal `player_connected:0` with clear fields when possible, followed by EOF. EOF always invalidates. Saturated writers are closed without queuing an unbounded update backlog.

## Offline proof and operating limit

`c3_status_stage.py` writes only to a newly created offline directory. It requires exact CLI bytes and exact stock, volume-v2, or current palette-v2 Squeezelite provider bytes. The rendered startup hooks compose with the existing provider and close their feed on unload. They are **not** accepted by the older stock/volume/palette installers; don't bypass their digest guards. A dedicated guarded transaction and an approved quiet coordinated client rollout would be needed. No live changes, C3 identity, key, IP, or title appears in these test sources.

```sh
MA_FIXTURE=/path/to/stock-site-packages \
MA_PALETTE_FIXTURE=/path/to/stock-site-packages \
  python3.14 -m pytest -q patches/music-assistant/test_c3_status_lms.py
```

The exact-source replay checks the original Telnet parser, MA event bus, C3 volume-v2 dispatch and canonical MA source metadata with synthetic players and a disposable loopback socket. It does not play audio or measure physical control latency.

## Exact paired rollout and rollback tool

`c3_status_install.py` is a separate transaction for the **deployed palette candidate** (`493d53d`, MA 2.10.16 / aioslimproto 3.2.3) and its existing C3 transport and volume-v2 bytes. It refuses stock instead of silently installing over another baseline. It verifies all companion files and their backups, the original private palette rollback, owner-selected C3 MAC (must equal the exact existing volume target), and its connected IPv4 peer. It does not read or write the optional palette key. No source other than the status helper and the single Squeezelite provider derivative is changed.

Run the read-only gate first, replace the example values with the approved private device identity, and retain the full reported MA container ID. Commands below require the existing trusted SSH aliases. The tool also checks the actual C3 `mcud` process executable and native `-o` mode, board init hash, and event-feed opt-in without printing the environment, names, tracks, addresses or queue content.

```sh
python3.14 patches/music-assistant/c3_status_install.py --check \
  --player-mac "$c3_mac" --expect-c3-peer "$c3_peer"
```

Once an operator explicitly opts in and verifies a quiet window on **all** MA audio, apply the exact staged provider plus helper and audited event-capable Rust ELF as a **local verification input**. The compatible Rust ELF is checked, not uploaded or installed by this script. It is safe to load the server first while the known legacy C3 build remains: the selector is armed, but no feed starts until the matching firmware explicitly subscribes. It is not a live runtime event proof until that firmware is installed with the board-scoped init and returns `ma_status_feed=events`. `waiting` means its opt-in is running but has not accepted an initial snapshot. Ordinary listener configuration and other MA players are unchanged.

```sh
python3.14 patches/music-assistant/c3_status_install.py --apply \
  --player-mac "$c3_mac" --expect-c3-peer "$c3_peer" \
  --expect-container-id "$ma_id" --stage "$verified_status_stage" \
  --paired-rust "$exact_event_elf" --owner-opt-in --quiet-window-confirmed --restart
```

`--restart` is optional and is never performed for a no-op. The owner quiet-window flag also covers MA providers that are not visible through LMS. In addition, the tool checks closed C3 PCM, connected LMS renderers stopped/off, and known Soloist sessions released (including no active paused session) before writes and again at restart. Spotify's crash reporter is excluded only when its executable and both private storage arguments match a verified running Soloist daemon; that daemon is still checked normally. Orphaned, unknown, and malformed processes block the gate. It writes the helper first, provider second, and owner selector last under the common venv lock. The private durable backup contains the exact previous **palette provider**, not its original stock or volume-only predecessor. It verifies the same full Docker ID and running generation before one restart; it independently verifies a newer `StartedAt` on the same ID, exact requested disk state, MA HTTP readiness and the recognized C3 peer. It does not trust or parse the restart command's stdout and never retries a restart. No-op `--apply` after separately staging files is not an implicit activation command; arrange a distinct verified quiet restart/reload if needed.

Before rolling back MA while preserving C3 control, **disable C3's event-only opt-in first** using its independent device rollback. It deliberately has no polling fallback. Then in a quiet window use the same common MA/C3 pin arguments with `--rollback --quiet-window-confirmed --restart` (no stage/ELF/opt-in arguments). This removes only the recognized selector and matching helper and restores the exact former MA palette provider. It does not restore stock, weaken volume/transport, or modify the palette credential. Unknown changes are refused. For an interrupted recognized stage, rollback repairs only verified files; helpers-only cleanup does not restart. Never re-run a restart blindly following loss of communication.

The idle guard normally matches each running process to its executable inode. If the add-on specifically denies access to its `/proc/PID/exe` with `EACCES`, the guard accepts only the pinned Soloist 1.3.10.71 binary at MA's canonical install path, and checks canonical instance storage and unchanged PID generations and arguments around the native `ctl now` checks. This still checks each actual daemon and still blocks active paused playback. It is not proof of the mapped executable inode on a restricted kernel; an unknown installed hash, other permissions failure, or ambiguous runtime identity requires review rather than proceeding.

### Repair the known initial rollout provider

The known early event-status provider `4ca2d425…` placed the hook inside the numeric mixer callback instead of provider startup. Thus native `c3listen1` could echo without subscribing, and a valid mixer change could hit an undefined variable after setting volume. The current exact installer identifies `defective-events` only with that precise provider, the verified unchanged helper, the selected private file and the verified original palette backup. Applying the corrected stage repairs **only the provider**; in a confirmed quiet window the same explicit restart option loads the corrected hook before SlimProto starts. Rollback instead restores original palette bytes. The repair never treats other provider hashes as this known bug. Full rendered-provider tests execute startup and the mixer on stock, exact volume-v2, and the composed palette/volume-v2 server.
