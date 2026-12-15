# Wi-Fi setup for the MA-only C3 appliance

This candidate is for the separate OpenWrt 25.12 Music Assistant-only image.
It does not replace the historic 23.05 build or install anything onto a speaker.
The factory C3 firmware and recovery workflow are separate.

Music Assistant and Home Assistant are the playback interfaces. The speaker's
Wi-Fi, AUX and Bluetooth hardware buttons still use the native panel firmware.
The setup portal does not implement volume, source changes, transport, presets,
alarms, MQTT, root account management, reboot, firmware upload, or raw MCU access.
There is one setup endpoint, `/setup-api`, and no old `/api` alias.

## Commissioning

- The generic image ships with the setup AP off and **without a shared password**.
  Provision the owner's SSH public key and verify wired recovery before using the
  image. Recovery binds SSH to the DHCP Ethernet interface and disables password
  authentication. Do not copy the old network, web or account configs into the image.
- From the confirmed wired maintenance session, provision a private unique
  WPA2 setup key (16–63 printable characters) for this unit without putting the
  value in the build tree, terminal history, logs or handoff. Run
  `wifi-reset-ap --arm` from that session; leave Ethernet connected while setting
  up Wi-Fi. The AP is authorized for ten minutes, not for incidental Wi-Fi outages.
- Join the setup AP, then open `http://setup.audiopro` or
  `http://10.10.10.254` in a normal browser. The portal binds only to the AP
  IPv4 address and requires both endpoints on the AP subnet, the active setup
  window, and a same-origin form submission. It does not redirect Internet
  requests or expose an administrator login.
- Choose WPA2-Personal (8–63 printable ASCII characters or exactly 64 hex digits)
  or explicitly choose Open. A genuinely open SSID cannot take a password.
  The portal does not configure WPA3-only or unknown security, and refuses to
  change the security of an already saved SSID. It clears stale channel and
  BSSID hints before trying the new configuration.
- A station lease, not merely association or working Ethernet, ends commissioning.
  If association or DHCP fails, the same private AP can reopen while the window
  remains active. If the window expires first, the monitor restores its
  owner-only, RAM-held copy of the preceding wireless config and reloads Wi-Fi.
  A reset/power loss erases that copy and window; it does not promise to undo a
  station credential already committed to flash. Wired recovery remains the
  required way to recover in that case.

The local HTTP payload is not TLS. The AP link depends on the unit's private WPA2
key; use this Wi-Fi setup only in the intended environment. The password isn't
in a URL, response, log, process arguments, or code. OpenWrt must keep the station
credential in its native `/etc/config/wireless`; this is not encryption at rest.
A raw WPA2 PSK is still a usable secret. Keep the config and flash backup private.

## Release checklist

- At image assembly, include only `uhttpd`, `uhttpd-mod-lua`, `liblua`,
  `libuci-lua`, `iwinfo`, the Wi-Fi stack, and scoped DHCP/DNS dependencies for
  setup; do not enable `uhttpd-mod-ubus`, LuCI, or the legacy broad HTTP/HTTPS rules.
  No changes to the Ethernet/STA IP metrics are part of this candidate. Confirm one
  DHCP profile per real interface in the assembled image, AP DHCP only for setup,
  and no duplicated IPv4 default route or new forwarding.
- If pruning other compatibility helpers, the native daemon's local
  `trigger_preset` ubus method still enters the old shell preset path, even with
  `-o`; route or reject that RPC before deleting its remaining dependencies.
  MQTT library linkage is separate from network use. Verify the runtime has one
  Squeezelite identity and native MA playback with no legacy renderer/API fallback.
- `lua5.1 tools/test_web_access.lua` checks the real Lua dispatcher with all
  effects mocked, including explicit WPA2/open/hex cases, rejecting WPA3 and
  out-of-window/LAN/admin requests, and failed configuration writes.
  `tools/test_wifi_fallback.sh` exercises the fallback state machine with fake
  netifd, UCI, player-independent Wi-Fi and service state.
- `tools/test_web_http_qemu.sh UNPACKED_MIPS_OPENWRT_ROOT` exercises the real
  uhttpd/Lua HTTP boundary in an isolated loopback namespace, with mocked UCI
  and no wireless devices. It also checks the uhttpd header table and the
  count/payload results of `uhttpd.recv`.
- These tests are offline. Before inclusion or flashing, verify in the actual
  25.12 image that a wired public-key login works; HTTP listens only on the AP
  IP; the deployed uhttpd CGI environment passes the same-origin guards; WPA2
  and open fixtures really associate and obtain leases; wrong credentials and
  no DHCP restore the intended private AP; expiry restores the recorded station
  config; and no audio or hardware input regresses. The private key onboarding
  and deliberate recovery arrangement are required gates, not defaults to skip.
