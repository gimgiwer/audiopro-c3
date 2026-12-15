# MA palette over the existing C3 LMS connection

This is an **offline, opt-in server candidate** for Music Assistant 2.10.16 /
aioslimproto 3.2.3. It does not start a listener, worker, playback action or new
audio path. It neither fetches art nor needs a Home Assistant or Spotify token.
See [the canonical cover mapper](C3_MA_ART_PALETTE.md) for what counts as
current art and why buffering, crossfade and lossless playback are unaffected.

The verified provider adds one optional pre-start hook. No key path in the
environment (default), no enabled Telnet port, unusable key, or invalid target:
no hook is enabled. The two optional environment values are
`C3_PALETTE_PLAYER_MAC` (the selected lowercase, nonzero unicast C3 LMS ID)
and `C3_PALETTE_KEY_FILE` (absolute path **only**, not its contents). The
pairing key must be 32 raw random bytes, not hexadecimal text, owned by the
MA process user and stored in a regular 0400 or 0600 file in a private parent
directory. A symlink, another owner, broader permissions, or a zero or
wrong-length key is rejected. Provision the same dedicated key privately to C3;
do not reuse any account credential or put the key itself in env, argument,
installer, docs, or logs. There are no household values in this candidate.

## Trust and compatibility

- The hook wraps **only this provider instance's** TCP handler before
  `SlimProtoCLI.start()` listens, and wraps rather than replaces the installed
  v2 mixer callback. Other commands continue through the original handler
  and built-in fallbacks; no changes to `player.py`, Spotify, CLI package,
  C3 transport, queue/source selection or HA. JSON-RPC/CometD cannot use the
  initiating TCP connection's one-shot challenge.
- On a verified fetch, read only the explicitly configured direct,
  connected Squeezelite player owned by this provider. The provider's
  SlimClient must match the active connection object. Grouped/synced or
  unavailable players, stale sessions, paused/idle, unresolved art and
  invalid metadata return a signed clear, not a previous album cover.
  The snapshot does no I/O and does not ask MA to resolve more metadata.
- HMAC authenticates and binds a reply to this poll, **not encryption**.
  An on-path observer can see the nine color bytes and palette update timing.
  The stock LMS listener keeps its existing access model. Its debug logger
  can record ephemeral request tags and nonces; no key, media metadata, or
  palette output is added to logs. Leave verbose CLI debug off in normal use.
- Client policy: one outstanding exchange at about 1 Hz with a local
  monotonic deadline, fresh nonce each time, exact echo and tag checks.
  No new poll unless the physical speaker's Wi-Fi source and selected
  player are confirmed. Never prioritize palette ahead of panel/control
  traffic. Consider the last palette stale on disconnect or expiry. The
  C3 relay and ball define downstream DBPL sequence/TTL and LED current
  limits; neither is implemented by this patch.

## Fixed wire format

On the existing LMS TCP socket, a global `c3pal1` command has three fields.
Use ASCII, single spaces and LF. Opaque bytes below are lowercase hex, with
an alphabetic prefix so exact aioslimproto numeric parsing cannot coerce them.
The plus sign indicates byte concatenation, not a byte on the wire.

| Request | Response from the same socket |
|---|---|
| `c3pal1 h<C+hello-tag> ?` | `c3pal1 h<same> s<S+challenge-tag>` |
| `c3pal1 a<fetch-tag> ?` | `c3pal1 a<same> p<payload+palette-tag>` |

`C` and `S` are fresh nonzero 16-byte OS random nonces; tags are all 32 bytes.
The ten-byte payload is `03` and nine sRGB bytes in base, highlight, accent
order, or `01` and nine zero bytes for clear. No player/track ID, URL, title,
artwork, audio or motor state is in a palette wire line.

Tags are HMAC-SHA256 with the dedicated paired key. The transcript is ASCII
`c3-palette-lms/v1` + NUL + ASCII phase + NUL + six configured MAC bytes + C.
Phases are `hello`, `challenge`, `fetch`, `palette`. Append S for every phase
except `hello`, and the ten payload bytes for `palette` only. MAC and phase
are authenticated without adding an identifier to the wire.

MA issues one pending challenge per actual TCP handler task, after verifying
hello. Its monotonic TTL is two seconds and challenge creation is rate-limited
to one every 750 ms on the socket. Fetch consumes the challenge **before**
reading state. Capturing a hello causes a different server nonce on replay;
an old fetch cannot be replayed on the same connection, after reconnect, or
after restart. Unauthenticated rejection `x` never extends a lease. An old
unmodified server may just echo `?`. Rejection of malformed requests may
also echo extra tokens; require exactly three fields and the expected echo
and phase MAC for either color or clear.

## Reproduce without a server or speaker

Use Python 3.14 and unmodified **MA 2.10.16** / **aioslimproto 3.2.3** sources
arranged as installed modules under a local fixture. No key or hardware is
necessary to stage. The input must contain regular copies (not symlinks) of
`music_assistant/providers/squeezelite/provider.py`, `player.py` in the same
directory for the test, and `aioslimproto/cli.py`.

```sh
MA_LMS_FIXTURE=/path/to/stock-site-packages \
  python3.14 -m pytest -q patches/music-assistant/test_c3_palette_lms.py

python3.14 patches/music-assistant/c3_palette_stage.py \
  /path/to/verified-site-packages-fixture /path/to/new-offline-stage
```

The renderer accepts exact stock or exact C3 volume bridge v2 Squeezelite
provider bytes. If volume v2 was constructed for a different explicit
player, use `--stock-fixture <pristine-copy> --volume-target <configured-id>`
together so it re-derives and verifies those provider bytes. The renderer
also checks the exact CLI digest and compiles outputs before creating a
fresh staging directory. It only renders `provider.py` and two source helper
modules, prints their SHA-256 digests, and cannot apply, restart or roll back.
The old volume/preset installers will intentionally reject this different
provider digest. **Do not bypass their guards or reuse them to deploy this.**
A separate verified installation/rollback path and on-device testing are
still needed.

The tests use disposable localhost TCP, exact upstream parser/dispatcher,
staged provider startup, and existing volume/physical Play/Pause callbacks
with synthetic models and test credentials. They exercise noise, wrong
target/key, JSON, changed source, replay, expiry, reconnect, signed clear,
and cross-language HMAC vectors. No real playback or device actuation occurs.
