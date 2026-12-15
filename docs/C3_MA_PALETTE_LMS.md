# MA palette over the existing C3 LMS connection

This is an **offline, opt-in server candidate** for Music Assistant 2.10.16 /
aioslimproto 3.2.3. It does not start a listener, worker, playback action or new
audio path. It neither fetches art nor needs a Home Assistant or Spotify token.
See [the canonical cover mapper](C3_MA_ART_PALETTE.md) for what counts as
current art and why buffering, crossfade and lossless playback are unaffected.

The verified provider adds one optional pre-start hook. It requires the already
enabled Telnet CLI and a pairing file named `.c3-palette-pair` in MA's existing
storage directory (typically `/data` in the add-on). Absent is off. There is no
environment, settings-file or legacy raw-key fallback. Use this same record
format as C3's `/etc/mcud-palette.key`: exactly 78 bytes, the nonzero unicast
player MAC as 12 lowercase hex digits without colons, one ASCII space, 64
lowercase hex digits for a dedicated 32-byte random key, then LF.

The file must be regular, singly linked, mode 0600, and owned by the MA process
user. The immediate storage directory must have the same owner and cannot be
group/world writable. The directory and file are opened without following their
final symlinks. A malformed record, zero/all-zero data or insecure mode leaves
the feature off. Provision the record privately to both peers; do not put a
pairing key in environment values, arguments, source, test fixtures or logs,
or reuse account credentials. Protect data backups that would include this
file. No account or add-on settings changes are needed.

## Trust and compatibility

- The hook wraps **only this provider instance's** TCP handler before
  `SlimProtoCLI.start()` listens, and wraps rather than replaces the installed
  v2 mixer callback. Other commands continue through the original handler
  and built-in fallbacks; no changes to `player.py`, Spotify, CLI package,
  C3 transport, queue/source selection or HA. JSON-RPC/CometD cannot use the
  initiating TCP connection's one-shot challenge.
- After checking each proof, MA checks that the original private pairing file
  still exists with the same identity and secure mode. Removing, replacing
  or changing it revokes subsequent authenticated responses, even with an
  outstanding challenge. The old provider instance will not reload a key;
  start the provider deliberately after authorized re-pairing. The C3's
  normal lease expires when no new verified palette arrives.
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
  /path/to/verified-site-packages-fixture /path/to/new-offline-stage \
  --expect-deployed-c3-baseline
```

The renderer accepts exact stock or exact C3 volume bridge v2 Squeezelite
provider bytes. If volume v2 was constructed for a different explicit
player, use `--stock-fixture <pristine-copy> --volume-target <configured-id>`
together so it re-derives and verifies those provider bytes. The renderer
also checks the exact CLI digest and compiles outputs before creating a
fresh staging directory. It only renders `provider.py` and two source helper
modules, prints their SHA-256 digests, and cannot apply, restart or roll back.
The strict deployed-baseline switch additionally pins the active transport and
all three v2 volume files, their stock backups, and absence of palette helpers.
It refuses a custom target or even a dangling pre-existing helper link. For the
strict test, point `MA_FIXTURE` to an unmodified fixture with the Spotify and
Soloist provider sources along with the player and CLI modules.
The old volume/preset installers will intentionally reject this different
provider digest. **Do not bypass their guards or reuse them to deploy this.**

## Separate version-pinned installer

The read-only gate for the actual add-on is:

```sh
python3.14 patches/music-assistant/c3_palette_install.py --check
```

It reports the full running container ID, verifies versions and byte digests,
and does not restart or write. `--apply --stage <verified offline output>`
and `--rollback` both require `--expect-container-id <full ID from check>`.
The installer accepts only the pinned stage for the deployed **transport and
v2 volume** stack. It creates a separate protected original provider backup
under MA's persistent `/data`, preserves the volume-v2 bytes and original
provider permissions, and takes the same package-directory lock as the old
installers. The two helpers are inserted before the provider; a recognized
interrupted stage can be rolled back, and unknown bytes are never overwritten.
Rollback restores the exact former **volume-v2 provider**, not its stock
backup, before removing only the verified helper files. Existing Spotify,
transport and other companion sources are read for digest checks and never
written. No settings, pairing material, or HA files are read or written.

By default apply/rollback only changes disk: it does not claim that MA loaded
the result. Only add `--restart-quiet-window-confirmed` after confirming all
MA playback is idle and agreeing to a brief interruption. It restarts only on
an actual provider byte change and only the same ID and running generation.
A no-op or helpers-only cleanup does not restart. If a separate earlier action
left disk and running code out of sync, arrange an independent verified
quiet-window restart; re-running an idempotent install is not a restart
command. An unconfirmed restart gets at most one disk check, never an
automatic retry. MA HTTP, direct C3 reconnect and actual behavior still
require separate validation.

The tests use disposable localhost TCP, exact upstream parser/dispatcher,
staged provider startup, and existing volume/physical Play/Pause callbacks
with synthetic models and test credentials. They exercise noise, wrong
target/key, JSON, changed source, replay, expiry, reconnect, signed clear,
revocation between challenge and fetch, and cross-language HMAC vectors. No
real playback or device actuation occurs. The installer tests use disposable
snapshots and mocked SSH: changed sources, interrupted writes, rollback and
restart decisions are exercised without stopping any service.
