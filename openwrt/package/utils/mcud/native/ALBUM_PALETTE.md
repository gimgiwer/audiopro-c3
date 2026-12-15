# Optional C3 cover palette

This is a cosmetic-only link from the selected Music Assistant player's
authenticated RGB snapshot to the C3 LED relay. It neither contacts an
artwork host nor changes playback, sends audio to the sphere, opens a new
listener, or controls a motor. On the existing configured outbound LMS
connection, its private opt-in c3pal1 exchange is treated as an untrusted
byte transport. Both peers authenticate the exact per-pull exchange with
HMAC-SHA256. This provides integrity, not confidentiality; on the
existing C3→sphere UDP hop, peer tuple/audio freshness is a routing gate,
not cryptographic authentication.

- Left off by default. Local MIPS build opt-ins are
  `MCUD_ALBUM_PALETTE=1 tools/build_mcud_rust.sh …` and
  `C3_DBAT_ALBUM_PALETTE=1 tools/build_dbat_relay.sh …`.
  Both still require normal matching OpenWrt SDK inputs. Keep the
  existing baseline package and configurations unchanged.
- Enabling the compiled client additionally requires current MA-owned
  mode, matching discovered player and confirmed Wi-Fi from the live
  MCU source lease. Its local file `/etc/mcud-palette.key` must be a
  non-symlink root-owned regular file mode 0600: twelve lowercase hex
  characters of the approved canonical player address, one ASCII space,
  sixty-four lowercase hex characters encoding the deployment PSK, and
  one LF. Provision separately via a trusted administrative channel.
  The currently supported MA companion file uses the same private record format. Never put the key in argv, logs,
  repository data, or firmware images. Revoking or replacing the key
  invalidates the client's loaded generation; restart under ordinary
  policy to use a deliberately reprovisioned file.
- One active pull per second maximum, at most two seconds end-to-end.
  Both peers use OS-generated nonzero 16-byte challenge values.
  Fixed lowerhex framing and exact echoed request tokens; distinct phase
  HMAC domains bind both challenges, the local configured player, and
  exact color bytes for the final reply. An unsigned, malformed, old,
  duplicated or late reply cannot refresh colors. MA is responsible for
  authoritative current-track selection and returns authenticated clear
  if no applicable palette exists. No extra IDs, URLs or media strings.
- Saturated control TCP queues skip a new cosmetic line. A short TCP
  write uses only a separate bounded remainder to preserve framing;
  this does not use or resize the normal control queue. Ordinary control
  remains available if palette authentication or key checks fail.
  On disconnect/unconfirmed source/expiry, the client clears when
  possible and the sphere falls back on its own expiry.
- Palette data is exactly the existing 16-byte DBPL v1 packet, only on
  the same private Unix ingress as DBAT. The opt-in relay checks
  local provisioning metadata, existing confirmed Wi-Fi and recent
  successful outgoing LED-only DBAT before forwarding. It uses the same
  UDP FD and independent sequence; no more than one DBPL attempt per
  second, no retry. Exact 12-byte DBAT behavior remains independent.
  An active palette pending locally expires quickly; a valid clear can
  replace it. The optional sphere scene must pin the audio peer tuple.

Offline fixtures exercised the actual MIPS mcud and relay, exact MA
CLI parser and signed palette helper on isolated loopback. Missing,
insecure and removed key, unknown/AUX source, MAC tampering, expiry
clear and shared UDP tuple were verified without changing the C3 or
sphere, adding credentials, or enabling any real service.

## Optional event-driven palette

For the event-status profile, opt in with `mcud.main.ma_palette_push=1` after the paired Music Assistant `c3pal2` helper is staged and verified. A test launcher can pass `MCUD_MA_PALETTE_PUSH=1`. This client requires the existing event-status opt-in and its accepted initial snapshot. It uses the same TCP connection and private pairing key, confirms the exact discovered player and Wi-Fi source, performs one signed hello/proof on that connection, and then sends no palette requests. If option is enabled without an available event feed or v2-capable server, lighting stays on its base colors; there is no fallback to `c3pal1`. Existing deployments keep the old protocol unless deliberately opting into v2.

The push stream binds every snapshot to both connection nonces and strictly ordered sequence numbers. Active snapshots carry only the three LED colors. An unchanged, authenticated cached lease can refresh only that currently active, unexpired palette; it cannot start or revive one. The receiver expires it locally after six seconds. The server sends cached renewal at two-second cadence only while active, with no request or image fetch from the client. A same-color relay refresh extends the unchanged sphere's own lease without resetting the visual blend. Source loss, pause, disconnect and revocation clear the local state; after a source return a new full server palette is required. The existing LED-only DBAT/DBPL relay and motor gates are not modified.
