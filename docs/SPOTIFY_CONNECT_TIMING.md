# Spotify Connect timing on the C3

## Baseline

The same track has synced lyrics in local phone playback. In the Spotify app with the C3 selected over Connect, the highlighted line follows the vocals. Keep the two clocks separate: Soloist reports a position within the track, while LMS `time ?` counts from the beginning of a continuous render stream. Their difference is not a measure of acoustic latency.

On 2026-12-15 Music Assistant 2.10.16 and Soloist 1.3.10.71 sent stereo 24-bit / 44.1 kHz PCM in WAV to Squeezelite. The private PulseAudio server reported about 2.04 s of stream buffering and 0.19 s of sink latency. The C3 ALSA ring had a capacity of about 139 ms. Neither a ping nor the sum of buffer capacities measures the time from the app's highlighted line to the speaker.

## What can be changed

- The stock commercial Spotify SDK could be told when samples actually played. The installed Soloist exposes its own position for observation, not an API for Music Assistant to send back the C3 render position. A change to MA's displayed position alone cannot adjust the phone's Spotify lyrics.
- Keep the C3 DMA, Squeezelite, output format, and volume fixed. Test a lower PulseAudio target on the C3 Soloist process alone to see whether it changes control delay or audio stability. This is not a known fix for late lyrics. A faster audio path could make the signed error worse.

## Test the current three-second crossfade first

C3 Soloist had a 3000 ms crossfade enabled. If the lyric skew appears after natural track transitions but not after selecting the track directly, first compare with **Crossfade duration** set to 0 in **Settings → Plugins → Spotify Connect**. Saving reloads both Connect targets and can interrupt playback. Restore 3 and save to revert. This does not change Spotify quality or speaker buffers. A drift that also occurs after a direct start needs a separate clock check.

## Repeat the comparison

1. Select the physical C3, not its sync group. Use moderate fixed volume. Play the same version of two tracks in local Spotify and through Connect. If possible, use a second device to record the phone's highlight and the acoustic audio on one clock. A screen recording that captures only digital audio does not measure the speaker.
2. Compare the first line after start or seek and three to five lines in steady playback. Compute `T_highlight - T_vocal` for each matched line. A positive value means the lyrics follow the vocals. Note crackles and whether they occur in steady playback or around transitions.
3. For an A/B test, change one setting at a quiet boundary. Compare the same excerpts and inspect the active C3 stream's PulseAudio queue. Keep the change only if it improves the intended timing without a new dropout, crackle, or worse lyric offset. Restore the exact previous configuration otherwise.
