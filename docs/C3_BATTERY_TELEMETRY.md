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

## Optional HTTPS transport on existing uhttpd

This is only for a profile where uhttpd is **already active and permitted**.
The smarthome ROM profile disables uhttpd. Do not start it or widen its
access for battery telemetry. That deployment needs a separately reviewed
existing transport or a trusted relay; until then the smarthome HA sensor
remains unconfigured.

The existing Lua handler has one separate, read-only route:
`GET /api/battery`. It accepts the exact URI without a query string or a
body. It serves only a real TLS connection with matching socket peer and
listener IPv4 addresses. It ignores forwarded/Host addresses, does not
accept the setup network, and uses the dedicated `Authorization: C3Battery …`
scheme (not the administrator's Bearer token, cookies, or password).
It never redirects the route itself. A pre-existing global uhttpd HTTP
redirect runs before Lua; the client must start with HTTPS and never place
the credential in a URL.

The route is off until an installer creates a **regular private file**.
There is no default credential or configuration file. Use a root-owned
0700 directory `/etc/c3-battery/` and a regular root-owned 0600
`reader` file (atomic install, no symlinks). It must contain exactly
these three newline-terminated fields, in order:

```text
peer=<verified HA source IPv4>
listener=<designated C3 IoT IPv4>
token=<64 lowercase hex characters, freshly generated from 32 random bytes>
```

These are placeholders, not configuration values. Neither the file nor
any readable link to it belongs in `/www`. An installer must verify
file ownership/modes, that uhttpd already runs with access to it and that
the existing ubus socket is local. Do not relax permissions to get it
working. Configure a route only after verifying the actual socket source
(no shared NAT or proxy). Allow that source to the named C3 interface and
port and deny other sources where appropriate; leave existing admin rules
unchanged. Adding an allow rule on an ACCEPT zone is not isolation. Removing
the file disables the endpoint without other changes.

uhttpd invokes only the fixed local battery RPC with a one-second ubus
timeout, bounds bytes and validates the exact four-field response before
returning it with `Cache-Control: no-store`. Missing or malformed local
output returns 503; an honest unknown percent returns JSON null. A stale
sample keeps its true age; polling never refreshes it. Disabled or denied
requests return 404 on the battery route without invoking ubus. Existing
admin route checks, web server config, rpcd ACL, and firewall are unchanged.
There is no new daemon.

## Home Assistant example and deployment gates

`homeassistant/audiopro_c3_battery.yaml.example` is deliberately not loaded.
After verifying the transport, set `c3_battery_status_url` in HA's secrets
to the exact HTTPS URL and `c3_battery_read_authorization` to the **entire**
`C3Battery ` header value including its token. Keep it separate from all
other credentials and rotate it independently. Do not put it in a query,
command-line arguments, logs, or source control. The TLS identity and trust
must be provisioned by the installer: the certificate must be valid for
the URL name and trusted by Home Assistant (a private trust anchor is fine
if installed in the HA client trust store). Never turn off verification to
reuse a self-signed certificate. This patch does not provision certificates,
credentials, device init or firewall rules; an actual HA configuration
check is still required.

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
tests do not prove that the HA runtime or the actual speaker is ready.
For the HTTP route, run `lua5.1 tools/test_battery_http.lua` and
`lua5.1 tools/test_web_access.lua`. The latter covers the unchanged setup/admin
checks. `tools/test_battery_http_wire.sh OPENWRT-ROM-RUNTIME MIPS-MCUD [EXTRA-MIPS-RUNTIME]`
exercises actual MIPS uhttpd, Lua, and mcud with a synthetic TLS certificate
and serial frames, limited to a private loopback namespace.
