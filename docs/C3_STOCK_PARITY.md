# C3 factory behavior: compatibility checklist

Reference: vendor 4.2.337151 (2021) and the separate 2016 board dump, identified in
[Stock firmware analysis](STOCK_FIRMWARE_ANALYSIS.md). The
[owner's manual](https://fccid.io/document/3681642) defines public behavior;
generic Linkplay code is not proof that a particular C3 board has a feature.

| Area | Factory reference | Custom firmware status / acceptance gate |
| --- | --- | --- |
| Source control | Wi-Fi, Bluetooth and AUX. The UART control channel uses numeric PLM modes: 000, 006 and 005 respectively. | Rust understands these three source selections. Check boot, wake and all six manual transitions. Source control is not audio capture. |
| Digital audio | Linkplay streams the network source over I²S. | The supported path is Linux playback to the I²S DAC. Check actual output at 44.1/48 kHz, quiet changes and stable playback. |
| TV / input latency | The stock manual documents switching to Input Play for TV sound and depicts the TV on the connected-input restreaming page. | Test local low-latency AUX independently of restreaming. Do not send local AUX through the MA Wi-Fi queue just to drive lights. |
| Bluetooth and AUX | Own source and indicators. The manual also documents restreaming a connected input to a stock group; it does not identify a separate Bluetooth capture path. | Do not assume bypass/capture pins are wired. Check each local source independently with the network offline, including Bluetooth pairing, volume, audible output and switching back to Wi-Fi. Leave the light analyzer gated until a signal is demonstrably available. |
| Transport / volume | Front-panel play/pause and volume; the network stack publishes playback/volume status. | MA and mcud route Wi-Fi transport and volume. Keep the hardware's local-source behavior independent of MA. Physically verify both play and pause, mute/unmute and volume agreement with the app, including while disconnected. |
| Presets 1–4 | Recall by tap, store by hold; the 2021 controller has real recall/save paths and result feedback. | Optional local radio/event recall is not a full replacement. The Rust candidate now reports a failed save rather than false success, retains all four hold events, and passed UART response tests in MIPS emulation. Verify actual saving, empty slots, persistence and native MA recall before declaring parity. Do not silently substitute the last queue for an unidentified Spotify session. |
| Power / indicators | Power, source and battery indicators, with pairing and network setup behavior. | Compare cold boot, network unavailable, standby/wake, AC and battery, charging, and shutdown. Host emulation does not prove front-panel LEDs or power timing. |
| Spotify Connect | Stock endpoint runs on the speaker. | MA supplies the endpoint, then renders on the C3 with Squeezelite. Check transport, logical volume, Lossless and long-session timing. It is not the same implementation; external position/lyrics equivalence is not proven. |
| AirPlay / UPnP | 2021 ships an AirPlay daemon and UPnP renderer code. | Standalone has separate replacements; the current MA profile does not advertise them directly. Verify discovery, playback and volume before declaring parity. |
| Audio Pro app / multiroom | Stock Linkplay API and groups. | MA has its own integration and grouping, not the stock app or interoperability with stock Linkplay groups. State this difference explicitly. |
| Recovery | Vendor update asset and separate board dump. | Keep these local wherever device-specific, verify a RAM boot and a physical rollback path before any flash. A static image check is not a recovery test. |

For hardware comparison, capture only normal serial exchanges passively, with
no active UART probe or replay. Record firmware version, button, source, short
vs. long press, signals observed and expected action. Test with a dialed-down
output; for light-only validation the disco motor must be physically isolated.
