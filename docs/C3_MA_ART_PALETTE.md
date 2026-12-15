# Album-art colors without another audio path

This is an offline server-side adapter for MA 2.10.16, not an installed service.
It never reads files from a speaker, fetches artwork, registers a player,
samples audio, changes a clock, or sends a packet.

## Source and transition

- **C3 LMS status is only a display hint.** aioslimproto 3.2.3 serializes the
  SlimClient current/next item metadata, including `artwork_url`. It does not
  send image bytes. The Rust client reads the current index but carries forward
  a previous URL when there is no replacement. Spotify's live track can also
  change within one PCM stream without replacing the SlimClient item. Do not
  derive a palette from C3 status or its local “now playing” mirror.
- **MA already does the work.** MA 2.10.16 uses `modern_colorthief==0.2.1` MMCQ
  on a bounded thumbnail in a worker and produces six Sendspin color@v1 roles
  in `Player.state.current_media.palette`. It caches image bytes and palettes
  by provider/path, deduplicates requests, and prefetches the next ordinary MA
  queue item. Its async publication drops a result when the current artwork
  URL no longer matches. It is not Google's Material Color Utilities
  (Celebi/Score/HCT) or AndroidX Palette's Vibrant swatch API.
- **Normal playlists** use the direct player's MA queue and match the current
  item, queue generation, and current art. **Spotify Connect** instead normalizes
  Soloist's current track cover (preferring the large rendition) from provider
  metadata, then MA's active audio-source session publishes that art on the
  direct player. Its public `current_media.uri` names the source, not the current
  track. Use the claimed session's own track URI and matching art internally.
  A fallback source or station logo without current track art is not a result.
- `PaletteRoute.observe()` re-reads only an explicitly configured direct player's
  current snapshot, not an older event payload. It publishes only a changed
  3-color result or a clear. On idle, pause, disconnect, unavailable art,
  unresolved palette, or group/protocol mirror, clear rather than showing an
  old cover. Use MA's own current-media timing, not a new stream/timer or a
  claim about the exact moment the listener hears a crossfade.
- Repeated updates for the same palette object do not re-map it. The adapter
  owns no image cache; it retains one small palette and at most 32 opaque
  recently seen image/generation pairs to reject a reused mutable alias across
  nearby tracks. An immutable Spotify CDN image reference may legitimately stay
  the same across album tracks. MA's provider/path cache is still the source of
  truth for the bytes: an arbitrary alias is not a content fingerprint.

## Output contract

`tools/c3_art_palette.py` is a pure adapter for an in-process read-only MA hook
such as a selected-player state subscription. There is no hook registration,
network sender, token, server setting, or default enable in this change.
External MA consumers can observe public palette fields, but a public
player update alone does not carry the full Spotify track-ownership guard;
do not silently swap this adapter for an uncorrelated WebSocket relay.

Output is `{"version":1,"colors":["#RRGGBB","#RRGGBB","#RRGGBB"]}`
in **background/base, foreground/highlight, accent** order, or
`{"version":1,"colors":null}` to clear. It includes no titles, source or
track IDs, URLs, credentials, or image bytes. The C3 relay will own any wire
sequence and stale/expiry behavior. It remains separate from the audio DBAT
format, motor commands, Music Assistant credentials, and the PCM path.

The adapter converts using sRGB relative luminance and caps background,
highlight, and accent independently; it preserves at least 4.5:1 numeric
highlight/background contrast and never emits full-white/high-level colors.
The **receiver** still has to cap final output after gain, effects and
blending. This is not a measurement of on-device LED luminance or current.

## Offline proof

Supply reference copies of **MA 2.10.16** and **aioslimproto 3.2.3** sources
in a local fixture as they appear under `site-packages`. Exact source replays
need Python 3.14; the pure adapter does not depend on MA, Pillow, or ColorThief.

```sh
MA_PALETTE_FIXTURE=/path/to/stock-site-packages \
  python3.14 -m pytest -q tools/test_c3_art_palette.py
```

The optional pinned `modern_colorthief==0.2.1` and `Pillow==13.0.0`
test runs the exact MA quantizer on an image generated in memory, and checks
unreadable art. Without those test-only packages it skips that case. No
private art, third-party album cover, live playback, token, or service is used.

Primary sources: [MA native palette and cache](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/helpers/colors.py), [MA current-media state](https://github.com/music-assistant/server/blob/2.10.16/music_assistant/models/player.py), [Spotify Soloist's state and cover model](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api), [Google Material source-color extraction](https://github.com/material-foundation/material-color-utilities/blob/main/concepts/color_extraction.md).
