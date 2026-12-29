# Spotify Connect timing on the C3

## Baseline

The same track has synced lyrics in local phone playback. Through Smart Home Spotify Connect, the C3 audio trails the Spotify highlight. Soloist reports a position within the track. LMS `time ?` counts from the beginning of a continuous render stream. Subtracting these positions does not give the speaker's audio delay.

With Music Assistant 2.11.3, the median measured delay through Soloist's PulseAudio queue and the capture FIFO fell from 2.17 s on stock settings to 0.68 s at the 450 ms target, then to 0.32 s at 280 ms with a 16 KiB FIFO. The owner heard a smaller offset with each change. These figures cover the server's capture stage. The C3 ALSA ring has about 139 ms of capacity.

## What can be changed

- The commercial Spotify eSDK accepts a renderer position. Soloist's public WebSocket API exposes playback position for observation and `seek` for moving the audio. It has no command to report C3 renderer timing to Spotify. Changing the position displayed by Music Assistant alone cannot adjust the phone's lyrics. [Spotify Soloist API](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api#websocket-commands)
- Standalone uses librespot directly on the C3. Its Spotify position comes from the decoder and the player clock. Reporting the rendered position there would require accounting for the ALSA queue, including after a seek or an underrun. This change would apply to the Standalone endpoint.

## What the buffer tests show

Music Assistant's 500 ms initial burst permits sending available audio ahead of realtime. For a live Spotify stream, Squeezelite starts decoding after receiving 64 KiB, then waits for enough decoded frames. The ALSA backend sets its startup floor to twice the negotiated buffer size, or 6144 frames if ALSA accepts the requested 3072. The actual delay depends on how fast those queues fill and how much audio remains queued once playback starts. [Music Assistant live source pacing](https://github.com/music-assistant/server/blob/2.11.3/music_assistant/controllers/streams/audio.py#L5315)

In a QEMU test with a simulated ALSA startup floor, about 44 ms elapsed from the first synthetic HTTP audio frames to Squeezelite's stdout with the 500 ms burst allowance. Halving the input threshold from 64 KiB to 32 KiB produced the same result within a few milliseconds. With a 150 ms burst, a 32 KiB threshold and a 165 ms interruption in delivery, the test lost 2048 frames (about 46 ms at 44.1 kHz).

On the MA 2.11.3 server, an isolated test fed the installed FFmpeg output stage 20 ms blocks of synthetic PCM. FLAC and WAV both took about 41 ms median from block delivery to encoded bytes during steady output, with peaks near 102 ms. Reducing the FLAC block size from 4096 to 1024 samples and removing the encoder's realtime pacing each made less than 2 ms difference to the median. On the highly compressible test signal, FLAC did not produce 64 KiB in 1.8 s. The startup byte threshold therefore depends on the codec and content.

In FIFO-only tests on the MA server, PulseAudio targets below 280 ms gave longer gaps with 190–200 ms interruptions in the synthetic writer. With the target held at 280 ms, an 8 KiB FIFO reduced median server queue time by 12–35 ms compared with 16 KiB. Both FIFO sizes preserved the frame sequence in the tests with writer gaps up to 180 ms, and in the separate tests with a deliberately interrupted reader. Under 190–200 ms writer interruptions with FFmpeg reading, both sizes could insert silence and the result varied with the phase of the interruption. During user-started playback, measure Slimproto buffer occupancy alongside the PulseAudio queues to identify which part of the path still has headroom.

In active Slimproto `STAT` reports, divide `output_buffer_fullness` by 352.8 to get milliseconds of decoded stereo audio at 44.1 kHz. The input buffer reports compressed bytes on FLAC streams and needs a separate time measurement. Squeezelite already subtracts its ALSA delay when calculating elapsed playback time.

## Keep crossfade enabled

Keep the 3000 ms crossfade fixed when comparing capture settings. Take readings within a track and around track boundaries. A transition can introduce a jump that a single device offset cannot correct.

## Repeat the comparison

1. Select the direct C3 target. Use the same portion of a track and keep the volume fixed across changes.
2. Compare the first highlight after start or seek and three to five words in steady playback. Compute `T_vocal - T_highlight` for each matched word. A positive value means the audio trails the highlight. Note crackles and whether they occur during steady playback or at transitions.
3. For an A/B test, change one setting at a quiet boundary. Compare the same excerpts and inspect the active C3 stream's PulseAudio queue. Keep the change only if it improves the intended timing without a new dropout, crackle, or worse lyric offset. Restore the exact previous configuration otherwise.
