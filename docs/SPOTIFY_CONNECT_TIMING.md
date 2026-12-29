# Spotify Connect timing on the C3

## Baseline

The same track has synced lyrics in local phone playback. Through Smart Home Spotify Connect, the C3 audio trails the Spotify highlight. Soloist reports a position within the track. LMS `time ?` counts from the beginning of a continuous render stream. Subtracting these positions does not give the speaker's audio delay.

With Music Assistant 2.11.3, the median measured delay through Soloist's PulseAudio queue and the capture FIFO fell from 2.17 s on stock settings to 0.68 s at the 450 ms target, then to 0.32 s at 280 ms with a 16 KiB FIFO. The owner heard a smaller offset with each change. These figures cover the server's capture stage. The C3 ALSA ring has about 139 ms of capacity.

## What can be changed

- The commercial Spotify eSDK accepts a renderer position. Soloist's public WebSocket API exposes playback position for observation and `seek` for moving the audio. It has no command to report C3 renderer timing to Spotify. Changing the position displayed by Music Assistant alone cannot adjust the phone's lyrics. [Spotify Soloist API](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api#websocket-commands)
- Standalone uses librespot directly on the C3. Its Spotify position comes from the decoder and the player clock. Reporting the rendered position there would require accounting for the ALSA queue, including after a seek or an underrun. This change would apply to the Standalone endpoint.

## What the buffer tests show

Music Assistant's initial burst permits sending available audio ahead of realtime. In MA 2.11.3, the Slimproto stream waits for the 64 KiB threshold, then MA unpauses it on the buffer-ready event. Squeezelite's separate autostart path also has a decoded-frame floor. The ALSA backend sets that floor to twice the negotiated buffer size, or 6144 frames if ALSA accepts the requested 3072. [Music Assistant live source pacing](https://github.com/music-assistant/server/blob/2.11.3/music_assistant/controllers/streams/audio.py#L5315)

In a QEMU test with a simulated ALSA startup floor, about 44 ms elapsed from the first synthetic HTTP audio frames to Squeezelite's stdout with the 500 ms burst allowance. Halving the input threshold from 64 KiB to 32 KiB produced the same result within a few milliseconds. With a 150 ms burst, a 32 KiB threshold and a 165 ms interruption in delivery, the test lost 2048 frames (about 46 ms at 44.1 kHz).

A second QEMU test used the installed Squeezelite binary with MA-style unpause on buffer-ready. It sent sequence counters over a loopback HTTP PCM stream and clocked the player's stdout at 44.1 kHz. With 450 ms of initial audio available, reducing the input ring from 256 to 96 KiB or the start threshold from 64 to 32 KiB changed the first-frame time by at most 2 ms. All eight runs preserved the sequence with up to 180 ms of interrupted input. With 150 ms initially available, lowering the threshold brought the first frame forward by about 100 ms. During a 250 ms interruption, the 32 KiB threshold inserted 6144 silent frames versus 2048 at 64 KiB. These experiments bypass the speaker's hardware output.

With the same QEMU setup and a 450 ms source burst, reducing the decoded ring from 256 to 192 KiB moved roughly 75–160 ms from the decoded ring into the input ring. First-frame timing stayed within 5 ms of the control and the combined queue stayed within 13 ms. At 128 KiB the player inserted 6144–10240 silent frames, including 10240 in the run without an input interruption. At 256 KiB, a 320 or 360 ms source burst preserved the marker sequence with interruptions up to 250 ms, while a 280 ms burst inserted 2048 silent frames in the 250 ms case. That burst test starts with audio already available to send. It does not account for how quickly Soloist and FFmpeg can supply it.

On the MA 2.11.3 server, an isolated test fed the installed FFmpeg output stage 20 ms blocks of synthetic PCM. FLAC and WAV both took about 41 ms median from block delivery to encoded bytes during steady output, with peaks near 102 ms. Reducing the FLAC block size from 4096 to 1024 samples and removing the encoder's realtime pacing each made less than 2 ms difference to the median. On the highly compressible test signal, FLAC did not produce 64 KiB in 1.8 s. The startup byte threshold therefore depends on the codec and content.

In FIFO-only tests on the MA server, PulseAudio targets below 280 ms gave longer gaps with 190–200 ms interruptions in the synthetic writer. With the target held at 280 ms, an 8 KiB FIFO reduced median server queue time by 12–35 ms compared with 16 KiB. Both FIFO sizes preserved the frame sequence in the tests with writer gaps up to 180 ms, and in the separate tests with a deliberately interrupted reader. Under 190–200 ms writer interruptions with FFmpeg reading, both sizes could insert silence and the result varied with the phase of the interruption. During user-started playback, measure Slimproto buffer occupancy alongside the PulseAudio queues to identify which part of the path still has headroom.

## Direct Spotify playback on the installed C3

The direct C3 stream on MA 2.11.3 sent packed stereo PCM at 44.1 kHz and 24 bits. Its measured receive rate was 264.57 bytes/ms. Divide Slimproto `STAT` input bytes by 264.6 and decoded output bytes by 352.8 for this format. A compressed FLAC stream needs a different input calculation. Squeezelite already subtracts its ALSA delay from elapsed playback time.

With the 280 ms Pulse target and 8 KiB FIFO, 76 active samples gave a median capture queue of 302 ms. Across 155 active reports after startup, the speaker held a median of 186 ms in the input ring and 441 ms in the decoded ring, with a median of 627 ms for the sum within each report. Across 45 reports between 394 and 438 seconds, the input median fell to 130 ms while the decoded median stayed around 450 ms. Pairing each server reading with the nearest active speaker report within 550 ms gave 74 pairs. Their combined queue ranged from 780 to 1022 ms, with a median of 906 ms. These counters exclude the hardware output and cannot establish the offset between a lyric highlight and the audible word.

For a continuous PCM stream starting at byte zero, `received_bytes / 264.6 - elapsed_ms` also includes the time Squeezelite reports waiting at its output device. On the same 74 pairs, this gave a combined estimate of 962 ms median and 1046 ms at the 95th percentile, including PulseAudio. The residual beyond the two speaker queues had a median of 59 ms. This estimate already includes those queues. Discard samples spanning a seek, playback restart, format change or counter reset.

The ALSA stream kept the same start timestamp and advanced in all 154 active one-second samples. The panel daemon, Music Assistant and Soloist agreed on 6% volume.

An isolated PulseAudio and FFmpeg test on the MA server compared synthetic frame markers under writer stalls of up to 180 ms. A 400 ms initial read allowance introduced gaps in two late-reader runs. At 450 ms, all eight runs with 512- and 1024-frame writes delivered continuous markers in that single-stage test. When the FIFO reader opened before the writer, the first marker arrived 4–95 ms earlier than at 500 ms. Late readers saw little benefit.

A second test used both MA FFmpeg stages, with 20 ms PCM chunks between them and 24-bit WAV output. In two runs where the reader started 246–290 ms before the writer, the output contained 859 ms of leading silence at 450 ms read-ahead and 580–673 ms at 250 ms. When the reader started about 110 ms after the writer, both settings produced 23 ms of leading silence. These figures describe a synthetic producer and a private capture sink.

Both settings could insert silence between markers during the 180 ms stall tests. At 250 ms read-ahead, one run with 256-frame writes inserted 1536 silent frames. At 450 ms, a run with 1024-frame writes inserted 12800. The marker sequence was intact in both cases. A shorter read-ahead alone does not guarantee a shorter queue or uninterrupted playback. These tests have no physical audio output.

Two matched runs with a reader open about 250 ms before the writer compared 450, 360 and 320 ms of read-ahead. The first marker reached WAV output after 826–828, 746–749 and 650–660 ms respectively, with no gaps in those runs. With a reader starting about 120 ms after the writer, all three first-marker times fell between 172 and 190 ms. In one late-reader run, 360 and 320 ms each inserted 8704 silent frames, versus 3584 at 450 ms. Both shorter bursts passed the separate QEMU renderer test with one 250 ms interruption. Keep 450 ms for a buffering Soloist session until a change also passes the capture and encoding path.

The 2.11.3 patch selects 450 ms only for the direct C3 when Soloist reports an active, buffering session as MA resolves the source. This snapshot precedes the FIFO open. It cannot guarantee that the producer will still be buffering when FFmpeg reads its first block. The effect on live lyrics needs a separate listening check.

## Leading silence in the capture FIFO

A paced reader of the private PulseAudio 17 FIFO received 813 ms of zero frames before the synthetic writer submitted its first block. It read the first marker 37 ms after the writer started. The zero frames were already in the PCM stream before FFmpeg. Suspending the idle sink with `module-suspend-on-idle` gave the same raw prefix. In a separate run, a sink confirmed suspended before startup still yielded 859 ms of leading silence through the two FFmpeg stages after the producer connected.

Setting `use_system_clock_for_timing=yes` on the pipe sink reduced leading silence in an early-reader run from 859 ms to 232 ms. The same 8 KiB FIFO lost the first 6142 marker frames when the reader opened 123 ms after the writer started. The timed sink drops frames when the FIFO is full. A 256 KiB FIFO preserved the sequence with readers opening up to 387 ms late in these runs. Its capacity is about 743 ms of PCM, so a long enough reader stall can still cause frame loss. The installed sink uses backpressure. A live capture is needed to determine how much of the C3 delay comes from this startup condition.

Waiting for the direct sink to report queued audio before opening the FIFO cut one early-reader run from 739 to 43 ms with all markers preserved. In a separate pair with 512-frame writes and the same configured writer stalls, waiting for 120 or 180 ms of queued audio cut startup from 636 to 67–68 ms, but both runs inserted 12800 zero frames later in the stream. The control had no such gap. Combining the capture and WAV encoding stages into one FFmpeg process gave 830 ms versus 816 ms in an early-reader pair, and 169 ms versus 167 ms in a late-reader pair. Neither change is installed.

## Keep crossfade enabled

Keep the 3000 ms crossfade fixed when comparing capture settings. Take readings within a track and around track boundaries. A transition can introduce a jump that a single device offset cannot correct.

## Repeat the comparison

1. Select the direct C3 target. Use the same portion of a track and keep the volume fixed across changes.
2. Compare the first highlight after start or seek and three to five words in steady playback. Compute `T_vocal - T_highlight` for each matched word. A positive value means the audio trails the highlight. Note crackles and whether they occur during steady playback or at transitions.
3. For an A/B test, change one setting at a quiet boundary. Compare the same excerpts and inspect the active C3 stream's PulseAudio queue. Keep the change only if it improves the intended timing without a new dropout, crackle, or worse lyric offset. Restore the exact previous configuration otherwise.
