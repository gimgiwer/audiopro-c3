# Optional C3 Material Design 3 Vibrant (offline candidate)

The normal Music Assistant MMCQ route remains active unless this separate C3-only extension is both installed and explicitly selected. This candidate runs dark phone-platform **SchemeVibrant, 2025 spec, contrast level 0**. It uses HCT Material Color Utilities on a Celebi/Score seed obtained from the current album-art pixels, not the existing MMCQ colors and not an AndroidX Palette Vibrant swatch. Surface is the visual base, primary is the foreground glow, and tertiary is the accent. Existing C3 LED channel, luminance and contrast caps still apply; those emitted values are not uncapped Material UI tokens.

Only the already paired, authorized direct C3 on the existing authenticated v2 feed can receive it. The source must have a verified current track/queue and an **immutable Spotify CDN cover** (including MA's own queue when it presents that verified cover). Ordinary mutable URLs, currently unproved imageproxy aliases, local covers outside this scope, stale station logos and missing colors yield a clear instead of an invented or previous cover. No content or artwork ID crosses the palette wire: it still carries only the existing capped RGB triplet or clear. Audio bytes, the Spotify provider, playback, volume, status, Home Assistant, motor, E1.31, relay and C3/ball firmware are unchanged.

## Why this has no artwork poller or new HTTP path

The extension first reads the already-populated native MA alpha-preserving 512px built-in thumbnail cache (its exact hashed v2 JPEG cache key, optionally containing a PNG). MA's event loop reads the existing cache’s memory tier; a single worker can read an MA-owned, non-symlink regular cache file with a 2 MiB maximum. Ordinary cold native palette extraction makes the thumbnail, then emits a player update. A persisted native MMCQ result (e.g. after restart or thumbnail eviction) can emit the same player update without making any thumbnail. The native ready event alone is not proof of available bytes.

Only after that native-ready event and a local byte miss, the opted-in worker may read the same already-authorized immutable HTTPS page on **i.scdn.co/image/<40 hex>** once for that current track/cover generation. It uses a fresh TLS-verifying aiohttp session with no cookies, credentials, referrer, proxy or environment/netrc inheritance. No redirect, encoded response body, or internal retry is allowed. At most 4 seconds and 2 MiB streamed compressed image bytes; decoding is confined to static JPEG/PNG/WebP ≤2048 per side and ≤4,194,304 pixels, then the native alpha-preserving 512 encoding convention is used in memory. Nothing is written into MA's cache or fetched from an arbitrary address. The only network recipient is the same Spotify cover origin, not a color service. The old native unbounded/unverified artwork fetch helper is not used by this extension.

The work queue keeps only the newest generation, checks direct player and matched track/cover after each await, cancels stale CDN I/O, and never sends an old result. Up to 16 role results plus 16 recent miss outcomes keyed by private hashes are stored in memory; no background retries, persistent artwork storage or metadata is added. A missing file and unavailable/rejected origin leaves the palette clear for that generation. Any ongoing v2 visual lease refreshes only the last verified capped colors while genuinely active.

## Runtime and audit gate

- This is a staged alternative over the exact corrected v2 palette provider. Run `c3_palette_md3_stage.py` against an offline installed-shape fixture with the approved palette-v2 provider, helper set, the exact aioslimproto parser, and MA 2.10.16's `helpers/images.py` and `helpers/colors.py`. It outputs only a pinned provider delta and two Python modules in a newly created directory. It does **not** make a selector, write an enrollment, change the existing pair or rollback, install a package, or restart anything. The current stable installer deliberately rejects the new provider hash.
- For a later independently audited install only: the optional selector `.c3-palette-md3` in MA storage must be an owner-only 0600 regular file, single link, containing exact ASCII `md3-vibrant-2025` plus LF. The selector is evaluated at provider init. Absent means unchanged MMCQ v2 behavior; present but invalid, unsupported or with a failed test vector means authenticated clear, never a silent algorithm downgrade. Pairing and any normal v2 revocation are unchanged. Changing this separate algorithm choice requires a deliberate provider reload/rollback; existing pair withdrawal still clears without another audio restart.
- Exact dependency: `materialyoucolor==3.1.0`, CPython 3.14 x86_64 manylinux wheel hash in `requirements-c3-md3-amd64-glibc.txt`. Reuse MA's existing Pillow 13.0.0, do not upgrade shared dependencies, and do not install dependencies on live MA from this stage. No wheel, third-party code bundle, media, private key or user identity is included. The Python wrapper is MIT; its upstream Material Color Utilities code is Apache-2.0. Preserve both attributions and appropriate source license/notice files if redistributing the wheel. Reference: [Google's pinned SchemeVibrant](https://github.com/material-foundation/material-color-utilities/blob/e7dd2e6b54aa20d9a820aa11598a020e04ff9aa1/typescript/scheme/scheme_vibrant.ts), [Google Apache-2.0](https://github.com/material-foundation/material-color-utilities/blob/e7dd2e6b54aa20d9a820aa11598a020e04ff9aa1/LICENSE), and [pinned Python implementation](https://github.com/T-Dynamos/materialyoucolor-python/tree/6f582e5432a111e4afcdc1047050e0a95df8df85).
- The isolated extractor matched 1,032 official TypeScript scheme vectors. Synthetic magenta #9A1759 yields uncapped #210219/#FF88B5/#A2A2FF and capped #1C0115/#956E7B/#545487. This is scheme parity, not a claim that seeds match every app's cover extraction or that wall colors match sRGB exactly. CPU work is run in one off-loop job, but the tested native extension can briefly hold the Python GIL. Physical color and any effect on low-latency playback still require a separately approved A/B window.

Offline test:

```sh
MA_FIXTURE=/path/to/exact-2.10.16-sources \
  python3.14 -m pytest -q patches/music-assistant/test_c3_palette_md3.py \
    patches/music-assistant/test_c3_palette_md3_liveness.py \
    patches/music-assistant/test_c3_status_startup.py
```

### Guarded operator transaction from the verified palette-v2 stack

The dedicated MD3 installer accepts only the new four-file stage over the verified palette-v2 predecessor. It unpacks the pinned wheel and separately pinned Google Apache-2.0 license into one owner-private vendor tree (not the shared venv), verifies that tree and module origins, and requires CPython 3.14 x86_64/glibc 2.41 with the matching SOABI. It exercises a real synthetic RGBA cover through native Celebi, HCT scheme and exact golden roles before changing the provider, both inside and after restoring the temporary import path. If that self-test fails, no MD3 selector or pair is promoted and no restart occurs.

```sh
tool=patches/music-assistant/c3_palette_md3_install.py
python3.14 -B "$tool" --check --expect-container-id "$full_ma_id" \
  --player-mac "$c3_player" --expect-c3-peer "$c3_peer"

python3.14 -B "$tool" --apply --expect-container-id "$full_ma_id" \
  --player-mac "$c3_player" --expect-c3-peer "$c3_peer" --stage "$staged_md3" \
  --wheel "$exact_offline_wheel" --google-license "$pinned_upstream_license" \
  --paired-rust "$verified_mips_v2" --owner-opt-in --quiet-window-confirmed --pair-stdin --restart
```

The optional enrollment is the same existing 78-byte opaque pairing record, generated once in memory and provided through private stdin to MA and to the already pinned C3 next-play guard. No shell argument/environment/log or temporary key file in the operator workspace; the installer maintains only its protected rollback fingerprint. With an already verified matching pair omit `--pair-stdin`; it will never overwrite a pre-existing pair. Existing inactive unpaired states stage without a key only if explicitly run that way and cannot light the ball. After the same-ID restart is independently verified, arm the C3 guard with exactly the same record; wait for its authenticated push readiness before any approved renderer switch, then let its existing next-play/expiry mechanism operate. C3 status/push acceptance alone does not demonstrate a physical color.

Both preflight and the immediate pre-restart gate require all supported renderers quiet and every recognized tracker inactive, including retained active-paused Soloist. If audio becomes busy after staging, the installer restores exact palette-v2 disk bytes and compare-revokes its own pair without touching the old running audio, only when both the exact container generation and target PID1 start ticks still agree. Ambiguous restart or process changes stop for inspection, never an automatic retry. `--check` reports **disk** only, not a physical A/B result.

For end-of-trial pairing cleanup use the same common arguments with `--revoke-enrollment` and **no restart**; it touches only its exact created private record/receipt. For full rollback use `--rollback --quiet-window-confirmed --restart` and no stage/vendor arguments. It restores the exact former palette-v2 provider, removes only recognized MD3 files and preserves the previous v2/volume/status backups and any pre-existing pair. No-op cleanup does not restart. Restore the C3/visual trial with its separate device guard.
