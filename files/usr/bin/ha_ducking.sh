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
flock -x 9 2>/dev/null || exit 1

# Retain the source levels, including zero and values below the duck level.
FADER_STATE=/tmp/ha_ducking.levels

duck_down() {
    local ctl raw
    [ ! -r "$FADER_STATE" ] || return 0
    for ctl in Music Spotify AirPlay Squeeze UPnP Alarm; do
        raw=$(amixer -c 0 sget "$ctl" 2>/dev/null | sed -n 's/.*: \([0-9]*\) \[.*/\1/p' | head -1)
        case "$raw" in '' | *[!0-9]*) continue ;; esac
        printf '%s %s\n' "$ctl" "$raw"
        amixer -q -c 0 sset "$ctl" "$((raw / 2))" 2>/dev/null || true
        amixer -q -c 0 sset "$ctl" "$((raw / 5))" 2>/dev/null || true
    done >"$FADER_STATE"
}

duck_up() {
    local ctl raw
    [ -r "$FADER_STATE" ] || return 0
    while read -r ctl raw; do
        case "$ctl" in Music | Spotify | AirPlay | Squeeze | UPnP | Alarm) ;; *) continue ;; esac
        case "$raw" in '' | *[!0-9]*) continue ;; esac
        amixer -q -c 0 sset "$ctl" "$((raw * 6 / 10))" 2>/dev/null || true
        amixer -q -c 0 sset "$ctl" "$raw" 2>/dev/null || true
    done <"$FADER_STATE"
    rm -f "$FADER_STATE"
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
