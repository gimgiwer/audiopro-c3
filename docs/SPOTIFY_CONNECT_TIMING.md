# Spotify Connect timing on the C3

## Baseline

The same track has synced lyrics in local phone playback. Through Smart Home Spotify Connect, the C3 audio trails the Spotify highlight. Soloist reports a position within the track. LMS `time ?` counts from the beginning of a continuous render stream. Subtracting these positions does not give the speaker's audio delay.

With Music Assistant 2.11.3, the median measured delay through Soloist's PulseAudio queue and the capture FIFO fell from 2.17 s on stock settings to 0.68 s at the 450 ms target, then to 0.32 s at 280 ms with a 16 KiB FIFO. The owner heard a smaller offset with each change. These figures cover the server's capture stage. The C3 ALSA ring has about 139 ms of capacity.

## What can be changed

- The commercial Spotify eSDK accepts a renderer position. Soloist's public WebSocket API exposes playback position for observation and `seek` for moving the audio. It has no command to report C3 renderer timing to Spotify. Changing the position displayed by Music Assistant alone cannot adjust the phone's lyrics. [Spotify Soloist API](https://developer.spotify.com/personal/documentation/soloist/reference/websocket-api#websocket-commands)
- For the next measurement, compare the Slimproto stream and output buffer occupancy with the server capture delay while keeping the DMA settings fixed. Measure occupancy during playback. Capacity describes how much audio a buffer can hold.

## Keep crossfade enabled

Keep the 3000 ms crossfade fixed when comparing capture settings. Take readings within a track and around track boundaries. A transition can introduce a jump that a single device offset cannot correct.

## Repeat the comparison

1. Select the direct C3 target. Use the same portion of a track and keep the volume fixed across changes.
2. Compare the first highlight after start or seek and three to five words in steady playback. Compute `T_vocal - T_highlight` for each matched word. A positive value means the audio trails the highlight. Note crackles and whether they occur during steady playback or at transitions.
3. For an A/B test, change one setting at a quiet boundary. Compare the same excerpts and inspect the active C3 stream's PulseAudio queue. Keep the change only if it improves the intended timing without a new dropout, crackle, or worse lyric offset. Restore the exact previous configuration otherwise.
