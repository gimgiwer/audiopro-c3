# C3 live audio audit for Music Assistant 2.11.2

Music Assistant already rejects a Spotify playback start when the selected player is unavailable and releases the Spotify session. The inspected source does not establish an unbounded server buffer during standby. No buffer patch was applied.

## C3 update

The 2.11.2 patch shortens the direct C3 playback debounce to 150 ms once the same session has been active for at least 500 ms. Target transfers and new sessions retain the stock window. The delayed task checks that the C3 session is still active before dispatch. The offline checks use a fake clock and transport.

## Verified behavior in the stock package

- `providers/spotify_connect/provider.py` matches the running container on disk, SHA-256 `0c214984d7a5d9d48da461b50b3387406b1620115243e5d0c65519f3ced4145d`.
- `_deferred_play_media_fire()` waits 0.5 seconds to debounce session changes. It catches `PlayerUnavailableError` from `play_media()` and calls `on_source_released()`. That method clears the active player and deactivates the Spotify backend.
- `_release_stream_claim()` deactivates Spotify when a consumed stream ends while Spotify still reports playing or buffering. A normal stream reopen gets a 1-second grace period.
- `SoloistBackend.get_stream_source()` supplies FFmpeg with `-readrate 1` and the existing 0.5-second initial burst. This burst supplies startup headroom. It does not impose a maximum end-to-end delay.
- `PipeSink.discard_unread_audio()` drains only the named pipe. Its contract permits this only when no reader consumes that pipe. Calling it while FFmpeg is active would take audio from the active reader.
- Source selection drains unread pipe audio only for a new claim while the backend is not already playing. It deliberately preserves audio at an active stream start or reopen.
- Squeezelite already uses a 0.1-second output start threshold for audio sources, radio and announcements, with a 64 KB stream start threshold. The ordinary track path retains its separate threshold.

## Evidence limits

The earlier read-only experiment was on Music Assistant 2.10.16. It measured an approximately 2-second private PulseAudio capture segment with no observed growth over 132 seconds. It measured neither speaker sound nor Spotify phone progress. It does not establish current 2.11.2 latency.

An amplifier asleep while Linux and Squeezelite continue consuming audio is a different state from a disconnected Squeezelite player. The unavailable-player handler cannot detect that amplifier state. A playback command reaching the host also does not prove that the amplifier woke.

## Next measurement

During playback started by the owner, compare MA player availability and state, Soloist playback position, MCU wake/play commands and the C3 ALSA hardware pointer at the same timestamps. This separates failure to wake from a stalled consumer or a bounded fixed delay. Preserve the existing ALSA and network headroom during this measurement.

Do not drain the active pipe, add another pacing loop, repeatedly restart the source, or flush the ordinary queue. Those changes can drop audible samples or disturb playback without removing upstream PulseAudio buffering. Any recovery at a confirmed long outage must invalidate the old stream session and restart only the C3 live source at the current source position.
