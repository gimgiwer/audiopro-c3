#!/bin/sh
# Advanced Home Assistant Audio Ducking & TTS Announcer
ACTION="${1:-play}"
TARGET="$2"
MODE="${3:-normal}" # normal | critical
CHIME="/usr/share/sounds/bell.wav"

# Hold the ducking lock for the whole run, whatever the action: mcud checks it
# before restoring a control somebody abandoned, and flock frees itself the
# moment this process dies - even on SIGKILL.
exec 9>/tmp/ha_ducking.lock
flock -x 9 2>/dev/null || true

# librespot owns the Spotify stage (it is the phone's slider, not our parked
# 100%), so that one has to be put back where it was instead of at max. Saved as
# a raw value: amixer's percent is the raw fraction rounded down to an integer,
# so a save/restore in percent walks the level down a step per announcement.
SPOTIFY_SAVE=/tmp/ha_ducking.spotify

spotify_level() {
    sp=$(cat "$SPOTIFY_SAVE" 2>/dev/null)
    case "$sp" in ''|*[!0-9]*) sp=255 ;; esac
    echo "$sp"
}

duck_down() {
    amixer -c 0 sget Spotify 2>/dev/null | sed -n 's/.*: \([0-9]*\) \[.*/\1/p' | head -1 > "$SPOTIFY_SAVE"
    # Two steps instead of one hop, so the ear gets a hint of a ramp
    amixer -q -c 0 sset Music 50% 2>/dev/null || true
    amixer -q -c 0 sset Spotify 50% 2>/dev/null || true
    amixer -q -c 0 sset AirPlay 50% 2>/dev/null || true
    amixer -q -c 0 sset Squeeze 50% 2>/dev/null || true
    amixer -q -c 0 sset UPnP 50% 2>/dev/null || true
    amixer -q -c 0 sset Alarm 50% 2>/dev/null || true
    amixer -q -c 0 sset Music 20% 2>/dev/null || true
    amixer -q -c 0 sset Spotify 20% 2>/dev/null || true
    amixer -q -c 0 sset AirPlay 20% 2>/dev/null || true
    amixer -q -c 0 sset Squeeze 20% 2>/dev/null || true
    amixer -q -c 0 sset UPnP 20% 2>/dev/null || true
    amixer -q -c 0 sset Alarm 20% 2>/dev/null || true
}

duck_up() {
    sp=$(spotify_level)
    amixer -q -c 0 sset Music 60% 2>/dev/null || true
    amixer -q -c 0 sset Spotify $(( sp * 6 / 10 )) 2>/dev/null || true
    amixer -q -c 0 sset AirPlay 60% 2>/dev/null || true
    amixer -q -c 0 sset Squeeze 60% 2>/dev/null || true
    amixer -q -c 0 sset UPnP 60% 2>/dev/null || true
    amixer -q -c 0 sset Alarm 60% 2>/dev/null || true
    amixer -q -c 0 sset Music 100% 2>/dev/null || true
    amixer -q -c 0 sset Spotify "$sp" 2>/dev/null || true
    amixer -q -c 0 sset AirPlay 100% 2>/dev/null || true
    amixer -q -c 0 sset Squeeze 100% 2>/dev/null || true
    amixer -q -c 0 sset UPnP 100% 2>/dev/null || true
    amixer -q -c 0 sset Alarm 100% 2>/dev/null || true
}

case "$ACTION" in
    start|down)
        duck_down
        ;;
    stop|up)
        duck_up
        ;;
    play|tts|critical)
        duck_down
        amixer -q -c 0 sset TTS 100% 2>/dev/null || true
        [ -f "$CHIME" ] && aplay -q -D tts_in -- "$CHIME" 2>/dev/null || true

        if [ -n "$TARGET" ]; then
            if [ -f "$TARGET" ]; then
                aplay -q -D tts_in -- "$TARGET" 2>/dev/null || true
            elif echo "$TARGET" | grep -qE "^https?://"; then
                /usr/bin/play_stream.sh "$TARGET" tts_in 2>/dev/null || true
            fi
        fi

        sleep "${DUCK_TAIL_SEC:-1}"
        duck_up
        flock -u 9 2>/dev/null || true
        exec 9>&-
        ;;
    *)
        echo "Usage: $0 {start|stop|play <file_or_url> [normal|critical]|critical <file_or_url>}"
        exit 1
        ;;
esac

exit 0
