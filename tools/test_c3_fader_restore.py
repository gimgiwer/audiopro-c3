"""Exercise the actual fader functions with a fake mixer, without opening ALSA."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "files/usr/bin"

MOCK = r"""
set -eu
amixer() {
    case "$1" in
      -c) cat "$STAGE/$4" ;;
      -q) printf 'Front Left: %s [%s%%]\n' "${6%%%}" "${6%%%}" > "$STAGE/$5" ;;
      *) return 1 ;;
    esac
}
"""


def exercise(name, start, end, body):
    source = (ROOT / name).read_text()
    functions = source[source.index(start) : source.index(end, source.index(start))]
    with tempfile.TemporaryDirectory(prefix="c3-faders-") as directory:
        subprocess.run(
            ["sh", "-c", MOCK + functions + body, "test"],
            env={"STAGE": directory, "PATH": "/usr/bin:/bin"},
            check=True,
            timeout=5,
        )


def test_ducking_keeps_zero_and_never_raises_low_source_level():
    exercise(
        "ha_ducking.sh",
        "duck_down() {",
        'case "$ACTION"',
        r"""
FADER_STATE="$STAGE/levels"
for ctl in Music Spotify AirPlay Squeeze UPnP Alarm; do
    printf 'Front Left: 255 [100%%]\n' >"$STAGE/$ctl"
done
printf 'Front Left: 27 [10%%]\n' >"$STAGE/AirPlay"
printf 'Front Left: 0 [0%%]\n' >"$STAGE/Spotify"
duck_down
grep -q 'Front Left: 5 ' "$STAGE/AirPlay"
grep -q 'Front Left: 0 ' "$STAGE/Spotify"
duck_down
duck_up
grep -q 'Front Left: 27 ' "$STAGE/AirPlay"
grep -q 'Front Left: 0 ' "$STAGE/Spotify"
test ! -e "$FADER_STATE"
""",
    )


def test_airplay_resume_without_pause_and_muted_level_are_safe():
    exercise(
        "player_control.sh",
        "mute_ctl() {",
        "pause_airplay()",
        r"""
LEVEL_DIR="$STAGE"
printf 'Front Left: 10 [10%%]\n' >"$STAGE/AirPlay"
unmute_ctl AirPlay
grep -q 'Front Left: 10 ' "$STAGE/AirPlay"
mute_ctl AirPlay
mute_ctl AirPlay
unmute_ctl AirPlay
grep -q 'Front Left: 10 ' "$STAGE/AirPlay"
printf 'Front Left: 0 [0%%]\n' >"$STAGE/AirPlay"
mute_ctl AirPlay
unmute_ctl AirPlay
grep -q 'Front Left: 0 ' "$STAGE/AirPlay"
""",
    )


def test_alarm_restores_original_source_gains():
    exercise(
        "smart_alarm.sh",
        "duck_down_hard() {",
        "set_hw_volume()",
        r"""
PREV_FADERS_FILE="$STAGE/levels"
for ctl in Music Spotify AirPlay Squeeze; do
    printf 'Front Left: 255 [100%%]\n' >"$STAGE/$ctl"
done
printf 'Front Left: 27 [10%%]\n' >"$STAGE/AirPlay"
printf 'Front Left: 0 [0%%]\n' >"$STAGE/Spotify"
duck_down_hard
grep -q 'Front Left: 0 ' "$STAGE/AirPlay"
duck_restore
grep -q 'Front Left: 27 ' "$STAGE/AirPlay"
grep -q 'Front Left: 0 ' "$STAGE/Spotify"
""",
    )
