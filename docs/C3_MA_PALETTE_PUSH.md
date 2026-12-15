# C3 album palette: event feed candidate

This offline extension adds **one optional protocol on the same existing LMS TCP connection** as C3's `c3listen1` feed. No additional listener, polling worker, media download, audio modification, MQTT, or browser credential is involved. It exports only a bounded LED-only color triplet from the existing Music Assistant MMCQ palette adapter, not Google Material, not artwork pixels, and not a motor/brightness/effect command. Track identity, title, art URL, status and source identity are not part of this palette protocol.

It is inert unless the exact event-status provider loads its private selector, the already supported private palette pair matches that **same** direct player, and the authenticated C3 client explicitly signs a v2 subscription. The C3 must have first accepted the native `c3listen1` handshake on this very socket. Use a matching explicit v2-only C3 implementation, with **no silent fallback to the v1 fetch loop**. The pre-existing v1 service remains available to a legacy client until the first verified v2 migration. An active v2 subscription suppresses all legacy palette dispatch (not transport or volume). No change is made to live code, palette provisioning or device lights by staging.

## Wire

Use the existing LMS text-framing/escaping. Send one global request at a time; responses echo the request token and replace `?` with the respective result:

1. `c3pal2 h<client-nonce + tag> ?` => `c3pal2 h<...> s<server-nonce + tag>`.
2. `c3pal2 a<tag> ?` => `c3pal2 a<...> k<tag>`, then one complete signed initial state frame, even when clear.
3. `c3pstate2 e<event>` LF-terminated follows asynchronously. It can interleave with non-palette status or control responses; they are independent.

Each opaque field is fixed-size lowercase hexadecimal with its shown leading letter. The client and server nonces are independently obtained, nonzero 16-byte values. Use the existing raw unicast six-byte target MAC and raw private 32-byte pairing key. HMAC-SHA256 covers this byte string in order, and all tags are full 32 bytes:

```text
b"c3-palette-lms/v2\0" || phase || b"\0" || target_mac6 || client_nonce16 || server_nonce16 || body
```

- Phase `hello` has no server nonce or body. `challenge`, `subscribe` and `ack` have no body. Server challenge lifetime is 2 s from issue by its local monotonic clock. The client must independently use a bounded monotonic timeout and never promote colors based just on an ACK.
- Phase `event` has the first **15 bytes** as its body and a trailing 32-byte tag (47 bytes encoded before the optional LMS line ending). Body is unsigned big-endian sequence u32, kind u8, then ten bytes describing the LED-only payload. The first sequence is zero, every next frame increments by one, and v2 cannot wrap. New TCP means new fresh nonces and sequence. A replay, gap, unknown kind, invalid flags/length/tag or a closed link must not retain an unverified palette.
- Kind 0 is a complete snapshot. Payload is flag `03` and nine sRGB bytes in base, highlight, accent order, or flag `01` and nine zero bytes for clear. Kind 1 is only a visual lease renewal, always `03`, with exactly the previously accepted active colors. It must not be used as initial state, to change colors, or to revive an expired/cleared palette.
- Unsigned `x` means request refused, not authorization or valid visual state. Messages from the other socket, HA/CometD, unpaired/non-Squeezelite/incorrect peer and expired or consumed proofs cannot activate v2. The server independently checks private pair and matched native player.

## When events happen

The direct player's existing MA bus marks a snapshot dirty. It is re-read from **current** MA renderer state and the current native artwork generation, never from an older bus callback or from the C3 metadata file. Missing/unresolved/stale art, group takeover, pause/off or loss of the source clears the palette; unchanged colors are deduplicated. A server lease every 2 s exists only while actual active colors are cached. It checks continued authorization and playback eligibility, never reads art, and sends no polling request. When both sides are idle/clear, there is no palette timer or periodic wire traffic. The client uses its own monotonic 6 s lease, clears on EOF/local source loss, and does not retain its last color on invalid data. Backpressure drops the optional v2 feed rather than disconnecting music controls. Key withdrawal may send a final signed clear and then stops; expiry handles packets that cannot arrive. Separate C3-to-ball DBPL remains LED-only and source-gated; the native ball fallback and lamp gates are independent.

## Proof and limit

`c3_palette_push_stage.py` accepts only the digest-pinned **corrected** MA 2.10.16 / aioslimproto 3.2.3 status/palette source stack, writes to a new offline directory, and preserves original transport, volume and syntax. Use the dedicated installer below; the older status and palette installers reject this distinct stage. Exact-parser tests cover a mock physical player and synthetic artwork, zero idle traffic, authenticated zero-state then bounded visual renewals, transition to unknown art then new colors, revoked pairing, same-port mixer/status and replay across connections. They do not prove any visual response on real hardware. A version/hash-gated installation and independently verified compatible MIPS client/relay remain required before an authorized rollout.

```sh
MA_FIXTURE=/path/to/exact-2.10.16-sources \
  python3.14 -m pytest -q patches/music-assistant/test_c3_palette_push.py \
    patches/music-assistant/test_c3_status_startup.py
```

### Guarded operator transaction

The dedicated installer pins only the corrected status predecessor 404fffc2…, final palette push provider 16060a8f… and helper 6fdfb473…, and the tested MIPS v2 32b98804… and init 94d49b94…. It verifies the native status selector/helper and both rollback generations as well as transport/volume and palette companions. The operator supplies the current **full** Docker ID, selected player MAC and C3 interface IPv4, not a container name alone. The peer must report an active legacy-to-event migration state of `ma_status_feed=events` in the exact current event daemon or the tested v2 candidate. This tool performs no speaker, ALSA, E1.31, or disco writes.

```sh
tool=patches/music-assistant/c3_palette_push_install.py
python3.14 -B "$tool" --check --expect-container-id "$full_ma_id" \
  --player-mac "$c3_player" --expect-c3-peer "$c3_peer"

python3.14 -B "$tool" --apply --expect-container-id "$full_ma_id" \
  --player-mac "$c3_player" --expect-c3-peer "$c3_peer" --stage "$staged_ma" \
  --paired-rust "$verified_mips_v2" --owner-opt-in --quiet-window-confirmed --restart
```

With a pre-existing pair, the installer validates the private record selects the same player and leaves it byte-for-byte unchanged. With no pair, the above is dormant. For a coordinated new enrollment add `--pair-stdin` and have the private coordinator supply the **same generated record** to both endpoints through private stdin only. It is the existing 78-byte lower-hex MAC, ASCII space, lower-hex 32-byte random key and LF. Do not type it, interpolate it in a command, export it, paste it into chat or put it in a worktree. The installer will not overwrite a pair or implicitly activate a no-op. Its private receipt contains only the digest for compare-revoke, not the record. An install without `--restart` stages disk only; a subsequent no-op does not authorize or trigger a restart.

The owner quiet window covers MA audio not represented in LMS. Actual C3 PCM must be closed, all recognized native LMS renderers stopped, and all real Soloist sessions inactive (retained active pause blocks). The installer repeats the same idle checks after staging. It restarts exactly the verified container only when provider bytes change and independently requires a newer same-ID start time, HTTP, exact stage/pair state and the actual C3 event feed. Failed or ambiguous readiness is reported without a retry. This does **not** prove v2 pairing/visible color: C3's own guarded A/B must verify `ma_palette_feed=push` before changing the visual tap, and failure leaves the existing visual system alone.

To restore the same status/volume/transport stack, use `--rollback --expect-container-id "$full_ma_id" --player-mac "$c3_player" --expect-c3-peer "$c3_peer" --quiet-window-confirmed --restart` with the same tool. It restores the exact former status provider, removes only its verified v2 helper, and compare-revokes only a record created by this install transaction. The pre-existing pair, status selector/helper and old backups are preserved. A different replacement record blocks instead of being deleted. Helper-/receipt-only cleanup and no-op do not restart. Restore the physical A/B trial with its separate C3 guard; this tool does not control any light or motor.

To leave the code installed but disable the trial credential, use `--revoke-enrollment` with the same ID/MAC/peer flags **without** `--restart`. This path removes only this install transaction's matching private enrollment and its receipt. It requires the exact deployed MA stack but does not check or interrupt playback or require the speaker to be online. Any other/pre-existing pairing is left alone. An already withdrawn matching enrollment is normalized to an installed, dormant state (`push; paired=0`).
