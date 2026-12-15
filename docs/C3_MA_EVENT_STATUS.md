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
