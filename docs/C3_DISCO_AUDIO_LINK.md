# Direct C3 audio link

The link sends timing and coarse energy, not audio. An opt-in ALSA tap observes PCM already decoded on the C3. It keeps playback samples unchanged and drops analysis output when a receiver is unavailable. The analyzer is fixed point and sends only light-control vectors. Keep the standard ALSA path as the default until the hardware test.

## Stream contract

- Use the optional `c3-dbat-relay` package with `c3tap` on the C3 and DBAT v1 port 5569 on the ball. The package is discoverable in the build tree but not selected by default; its UCI service starts disabled. The relay forwards only when mcud reports Wi-Fi as the output source. Send only the LED sync flag with the band levels, onset and sequence. Do not send motor flags, raw PCM, track identity, or credentials. Start at no more than 50 updates/s (600 bytes/s payload). A local relay owns the outgoing sequence so it needn't reset when a player reopens ALSA.
- The C3 and ball communicate directly on the LAN. Do not create another player or sync group in Music Assistant. HA may select an explicit DBAT scene, but it does not relay audio or drive the motor for that scene. Keep E1.31 available for existing separate effects.
- Monotonic time drives the vector cadence and expiry. PVE NTP is useful for diagnostic timestamps, not for clocking audio or starting the motor.

## Source coverage

Squeezelite/Spotify Connect is the active C3 stream. Other services need the tap on their actual output path. Test each configured renderer rather than assume it shares a PCM. The current kernel exposes a playback-only ALSA card. Old stock code and notes discuss both analog routing and I2S loopback; they do not prove that Linux can capture this board's AUX or Bluetooth signal. Leave those inputs unclaimed until a real capture path is verified. Don't mirror the last digital source into the light after switching inputs.

## Before enabling

Check equal playback bytes with and without the tap; then verify CPU, memory, ALSA errors, and light timing on the real hardware at lower and higher volume, with the motor disconnected or off. Check transitions and that a stopped or unplugged sender returns the lights to the chosen local effect. Measure the LED lead against a real audible onset; an ALSA buffer's capacity isn't the actual delay. Leave crossfade, output quality, and ALSA buffer sizes unchanged for the first comparison.
