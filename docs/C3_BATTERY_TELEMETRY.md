# C3 battery notice without MQTT (offline candidate)

## What is implemented

Rust `mcud` can optionally register a read-only **local ubus** method,
`mcud.battery_status`. It returns one `payload` string containing a small JSON
object. The method is absent by default; the Rust process environment value
`MCUD_BATTERY_TELEMETRY=1` is the only opt-in in this candidate. This is not
a change to procd, the existing web UI, rpcd permissions, or any firewall.
Do not expose the ubus socket or the ubus/rpcd HTTP interface to Home Assistant.

A trusted local consumer can inspect the payload with
`ubus call mcud battery_status | jsonfilter -e '@.payload'`.
The legacy `mcud status` has unrelated fallback values and is **not** the
source of this payload.

| Field | Meaning |
| --- | --- |
| `percent` | Numeric MCU report (integer 0–100), or `null` pending a valid UART frame. |
| `external_power` | Last physical MCU charge-on/off event, true/false or `null` before an event. True does not establish that the cells are still charging. |
| `sample_age_s` | Monotonic time since the percent frame, or `null` with no sample. Reading telemetry does not refresh this. |
| `mcu_low` | An explicit MCU low-battery event on this UART session, retained until a recovery report (≥21%) or a charge-on event. It is not inferred from a missing value. |

Legacy cached battery numbers and local FIFO test frames never populate this
telemetry. UART loss (including reconnect) and daemon restart invalidate it
until real reports arrive. The daemon sends no new UART commands for this
feature. Battery reports may be change-only, so an old observation is still
shown with its age; a new **numeric low alert** needs a sample ≤120 seconds
old. An explicit MCU low event can be meaningful without a percent. A new
alert requires known battery power: unknown does not count as unplugged.

## Home Assistant example and deployment gates

`homeassistant/audiopro_c3_battery.yaml.example` is deliberately not loaded.
After verifying an approved transport, configure **one** HTTPS GET resource
returning the object above directly, not the ubus wrapper. The template
expects `c3_battery_status_url` and `c3_battery_read_authorization` in HA's
secrets, the latter a dedicated read-only authorization header, never a
speaker administrator session/password, a HA admin token, or an SSH key.
Use a certificate HA already trusts and that matches the URL. No permanent
credential, server, proxy, or firewall rule is installed by this patch.

A potential deployment is a small **already trusted local relay** with one
exact GET path, fixed local ubus lookup, bounded result/timeout, no writable
methods, and no shell parameters from requests. Authenticate the HA client
only for the battery read endpoint and allow the observed HA source to the
chosen endpoint with explicit deny for other sources; leave existing admin
access rules intact. Do not treat a new allow rule on an ACCEPT zone as
isolation. If reusing a shared web port, also enforce the exact path and
caller at the HTTP handler. Pin the actual source/destination only after
measuring the installation; this fixture contains no private addresses.
Do not enable a read-only endpoint on an untrusted interface or relax the
existing API to get the sensor running. Until relay, identity, TLS, routing
and an HA configuration check are validated, deployment is blocked.

The example uses a single Home Assistant REST poll and a restore-state latch.
It presents a normal battery sensor plus one notification at ≤15% or an
explicit MCU alert, with known battery power. It rearms at a fresh ≥21%
report with the hardware warning clear. Merely plugging in momentarily,
leaving the middle band, losing the speaker, or restarting Home Assistant
does not send another notice. A first valid snapshot after startup is checked
too. The example uses HA's persistent notification (one id); if mobile push
is desired, add only a separately verified phone notify target. A timeout,
malformed payload, or unknown field never becomes a fake 0% or 100% reading.

A sudden rail drop can prevent the last report, even at a high pack level.
Do not turn offline status into a low-battery warning. This change does not
change keepalive, send fake playback, interfere with BMS protection, or
restore the legacy audible prompts. A local chime is deferred until it can
be tested independently of playback, source routing, mute and gain.

Offline checks: `cargo test --locked --offline` under the Rust package; run
`python3 tools/test_c3_battery_ha_fixture.py` with PyYAML and Jinja2. For the
actual Rust daemon entry point, run the existing `tools/test_mcud_parity.sh`
against the pinned OpenWrt runtime and C/Rust binaries with
`MCUD_TEST_BATTERY=1`. Its private QEMU/bwrap environment feeds serial frames
and reads the local RPC with MQTT disabled for the battery exercise. These
tests do not prove that a relay, the HA runtime or the actual speaker is ready.
