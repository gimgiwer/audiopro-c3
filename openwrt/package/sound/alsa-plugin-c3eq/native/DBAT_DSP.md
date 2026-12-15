# c3tap DBAT detector

The optional tap observes stereo S32_LE at 44.1/48 kHz. A 20 ms window
(882 or 960 stereo samples) resolves to one latest level vector. The PCM
left and right still reach the ALSA slave byte for byte. Unsupported
rates/channels do not analyze or send. The callback has no floating point,
allocations, per-sample division or IP socket.

Each input channel has its own DC servo, two cascaded low-pass poles
for bass, and a high-band split. The coefficients are fixed Q11 constants
for the supported rates, with nominal cutoff frequencies 30, 255 and
2250 Hz (not hard bins). The output bands are bass from the second low
pole, mids from the difference between the high and first low poles,
and highs from the residual above the high pole. These are overlapping
magnitude summaries, not FFT bins or RMS. Rectification is performed
per channel and the means include every sample, so stereo cancellation
and stride-induced treble phase dependence are avoided.

Band values are relative to a slow-decaying peak reference and bounded
0–255. Each rise reaches at least 75% of the target in one window and
93% in two; the release closes about a quarter of the remaining gap
per window. A kick is one bass-dominant positive edge above both the
previous level and running baseline, not a held note; there is a 100 ms
global cooldown that also spans filter silence. The sphere owns the
visual decay. Three quiet windows yield a last zero vector for an active
stream, then no vectors until sound resumes. These are lighting cues,
not measurements of acoustic SPL, tempo or genre.

Packet format stays DBAT v1: twelve bytes, LED-only flags 0x02, unknown
BPM zero, roll-over sequence. The tap keeps at most one latest vector;
its Unix datagram is nonblocking and drops instead of waiting. The
separate relay performs source gating, wrapping final sequence numbering
and rate-limited UDP. No PCM, title, artwork or motor-control data
travel through this path.

## Test evidence

The 44.1/48 kHz quarter-rate treble test includes a bass anchor. Changing
only the treble phase formerly changed the high byte 136→19 (44.1 kHz)
and 135→19 (48 kHz); the full-window result is 80 in all four cases.
At 48 kHz, a 950 Hz tone's bass leakage falls 74→21 (mids stay 255).
A 55 Hz tone remains bass-dominant. Detector state is 96 bytes (was 72).

Off-device MIPS QEMU with the firmware libasound: 20 s PCM trials are
bit-exact at both rates with either tap and with/without a listener.
Five alternating runs per case with a listener gave old/new median child
CPU time 0.1127/0.1219 s at 44.1 kHz and 0.1822/0.1930 s at 48 kHz.
A back-to-back accelerated test sometimes filled the socket and dropped
vectors on both versions, without changing audio. A paced isolated
tap→Unix→relay→UDP test preserved 583,680 PCM bytes and sent only LED
vectors; AUX/BT and invalidated source lease produced no UDP. These
are emulation and synthetic-audio results, not measured board CPU or
human judgement of the physical LED effect.
