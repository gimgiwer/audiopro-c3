# C3 LED-only audio relay (opt-in)

The optional Rust `c3tap` ALSA PCM copies S32_LE PCM unchanged. Its detector
supports stereo 44.1/48 kHz. Only a fixed 12-byte DBAT v1 vector goes to
`/tmp/c3-dbat/frames`; the plugin does not open a network socket. The
standalone relay checks the exact LED-only format, keeps the newest pending
vector for at most 100 ms, and forwards up to 50 packets/s to a configured
numeric private IPv4 address (default UDP port 5569). No PCM, playback
metadata, tempo or motor flags leave the system. Neither component saves
features to disk or retries a failed transmission.

The relay, Rust mcud, and player must run under the same uid. Only that uid
may enter the ingress directory or write the Unix socket. The relay forwards
only while Rust mcud holds a live, owner-only source lease and the MCU has
confirmed Wi-Fi via `MCU+PLM+000`. Boot, serial disconnect, unknown and
non-Wi-Fi sources block sending. The kernel releases the lease when mcud
exits, even after SIGKILL. A stale record or the legacy text file
`/tmp/audio_source` alone cannot start UDP. The legacy C daemon does
not supply this lease, so the relay stays silent with the C fallback.

Cross-build the relay with `tools/build_dbat_relay.sh` and the tap with
`tools/build_c3eq_rust.sh /path/to/libasound_module_pcm_c3tap.so`, setting
`OPENWRT_BUILDROOT` per the SDK. Build the optional OpenWrt package with
`C3_DBAT_RELAY_BIN` and `C3_TAP_SO` pointing to the verified MIPS artifacts.
It installs the relay, tap .so, and a disabled UCI service. It does not
replace c3eq, edit the ALSA graph, change playback routes, or enable
the service. Both manual ALSA wiring and explicit UCI enablement are needed.
