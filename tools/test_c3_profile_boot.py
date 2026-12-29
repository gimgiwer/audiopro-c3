#!/usr/bin/env python3
"""Replay package/overlay assembly and rcS without opening network or audio devices."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from textwrap import dedent

REPO = Path(__file__).resolve().parents[1]
PACKAGE = REPO / "openwrt/package/utils/mcud"

FUNCTIONS = r"""
config_load() { mock_config="$1"; }
config_get() {
    local value
    value="$(uci -q get "$mock_config.$2.$3")" || value="${4:-}"
    export "$1=$value"
}
config_get_bool() {
    config_get "$@"
    eval "value=\$$1"
    case "$value" in
        1|true|yes|on) export "$1=1" ;;
        *) export "$1=0" ;;
    esac
}
list_contains() {
    eval "case \" \$$1 \" in *\" $2 \"*) return 0 ;; esac"
    return 1
}
logger() { :; }
sleep() { :; }
"""

PROCD = r"""
procd_open_service() { mock_service="$1"; mock_started=0; }
procd_close_service() {
    if [ "$mock_started" -eq 1 ]; then
        : >"/tmp/running-$mock_service"
        printf 'start %s\n' "$mock_service" >> /tmp/trace
    fi
}
procd_open_instance() { :; }
procd_close_instance() { :; }
procd_running() {
    if [ -f "/tmp/stopping-$1" ]; then
        rm -f "/tmp/stopping-$1" "/tmp/running-$1"
        return 0
    fi
    test -f "/tmp/running-$1"
}
procd_lock() { :; }
procd_kill() {
    if [ -f "/tmp/manual-profile-on-stop-$1" ]; then
        uci -q set profile.main.auto=0
        uci -q set profile.main.mode=standalone
        return 1
    fi
    test ! -f "/tmp/refuse-stop-$1" || return 1
    if [ -f "/tmp/async-stop-$1" ]; then
        : >"/tmp/stopping-$1"
    else
        rm -f "/tmp/running-$1"
    fi
    printf 'stop %s\n' "$1" >> /tmp/trace
}
procd_set_param() {
    case "$1" in
        command)
            mock_started=1
            if [ "$mock_service" = mcud ]; then
                printf '%s\n' "$@" > /tmp/mcud-command
                rm -f /tmp/mcud-presets /tmp/mcud-standalone-preset-rpc /tmp/mcud-event-status /tmp/mcud-palette-push
            fi
            ;;
        env)
            if [ "$mock_service" = mcud ]; then
                shift
                for setting in "$@"; do
                    case "$setting" in
                        MCUD_MA_PANEL_PRESETS=*) printf '%s\n' "$setting" > /tmp/mcud-presets ;;
                        MCUD_STANDALONE_PRESET_RPC=*) printf '%s\n' "$setting" > /tmp/mcud-standalone-preset-rpc ;;
                        MCUD_MA_EVENT_STATUS=*) printf '%s\n' "$setting" > /tmp/mcud-event-status ;;
                        MCUD_MA_PALETTE_PUSH=*) printf '%s\n' "$setting" > /tmp/mcud-palette-push ;;
                    esac
                done
            fi
            ;;
    esac
}
"""

UCI = r"""#!/usr/bin/python3
import json
import shlex
import sys
from pathlib import Path
cache = Path("/tmp/fixture-uci.json")
if cache.exists():
    data = json.loads(cache.read_text())
else:
    data = {}
    for file in Path("/etc/config").iterdir():
        section = ""
        for line in file.read_text().splitlines():
            fields = shlex.split(line, comments=True)
            match fields:
                case ["config", _, section]:
                    pass
                case ["option", name, value] if section:
                    data[f"{file.name}.{section}.{name}"] = value
                case ["list", name, value] if section:
                    key = f"{file.name}.{section}.{name}"
                    data[key] = (data.get(key, "") + " " + value).lstrip()
    cache.write_text(json.dumps(data))
args = sys.argv[1:]
if args[0] == "-q":
    args.pop(0)
match args:
    case ["get", key] if key in data:
        print(data[key])
    case ["set", setting]:
        key, value = setting.split("=", 1)
        data[key] = value
        cache.write_text(json.dumps(data))
    case ["show", name]:
        for key, value in data.items():
            if key.startswith(name + "."):
                print(f"{key}='{value}'")
    case ["commit", name]:
        with Path("/tmp/commits").open("a") as trace:
            trace.write(name + "\n")
    case _:
        sys.exit(1)
"""

REPLAY = r"""
set -eu
enable_all() {
    rm -f /etc/rc.d/* /tmp/running-* /tmp/trace /tmp/mcud-presets /tmp/mcud-standalone-preset-rpc /tmp/mcud-event-status /tmp/mcud-palette-push
    for script in /etc/init.d/*; do
        [ "$(basename "$script")" = rcS ] || /etc/rc.common "$script" enable
    done
    : > /tmp/trace
}
reject() {
    if grep -Eq -- "$1" "$2"; then
        printf 'unexpected activation: %s in %s\n' "$1" "$2" >&2
        exit 1
    fi
}

boot_prequeued() {
    # Host shell stand-in for procd's one-time glob followed by per-path exec.
    set -- /etc/rc.d/S*
    for script in "$@"; do
        if [ -e "$script" ]; then
            "$script" boot
        else
            local code=0
            "$script" boot 2>/dev/null || code=$?
            test "$code" -eq 127
        fi
    done
}

# Rootfs enables both siblings and their config flags before the very first boot.
rm -f /tmp/fixture-uci.json
enable_all
test -L /etc/rc.d/S11profile-early
test -L /etc/rc.d/S90librespot
test -L /etc/rc.d/S15squeezelite
test "$(uci -q get librespot.main.enabled)" = 1
test -z "$(uci -q get mcud.main.ma_panel_presets)"
test "$(uci -q get mcud.main.ma_event_status)" = 0
test "$(uci -q get mcud.main.ma_palette_push)" = 0
test "$(uci -q get mcud.main.arbiter_policy)" = lifo
/etc/init.d/rcS S boot
grep -q '^start squeezelite$' /tmp/trace
reject '^start (librespot|shairport-sync|mpd|upmpdcli)$' /tmp/trace
test ! -e /etc/rc.d/S90librespot
test ! -e /tmp/mcud-presets
test ! -e /tmp/mcud-standalone-preset-rpc
grep -qx -- '-o' /tmp/mcud-command
test ! -e /tmp/mcud-event-status
test ! -e /tmp/mcud-palette-push
printf '%s\n' 'smarthome first boot: no local audio registered; optional MCUD bridges default off'

# Check the cached-path scheduler and a stale/explicit direct librespot start.
rm -f /tmp/fixture-uci.json
enable_all
boot_prequeued
reject '^start (librespot|shairport-sync|mpd|upmpdcli)$' /tmp/trace
uci -q set librespot.main.enabled=1
/etc/init.d/librespot start
reject '^start librespot$' /tmp/trace
printf '%s\n' 'cached boot paths and direct start: local Spotify cannot register in smarthome'

# The packaged mcud init, not a local replacement, receives the opt-in slots.
uci -q set mcud.main.ma_panel_presets=2,4
uci -q set mcud.main.ma_event_status=1
uci -q set mcud.main.ma_palette_push=1
/etc/init.d/mcud restart
grep -qx 'MCUD_MA_PANEL_PRESETS=2,4' /tmp/mcud-presets
grep -qx 'MCUD_MA_EVENT_STATUS=1' /tmp/mcud-event-status
grep -qx 'MCUD_MA_PALETTE_PUSH=1' /tmp/mcud-palette-push
test ! -e /tmp/mcud-standalone-preset-rpc

# Explicit transitions: old renderer stops before the next owner starts.
: > /tmp/trace
uci -q set profile.main.mode=standalone
/etc/init.d/profile start
test "$(head -n 1 /tmp/trace)" = 'stop squeezelite'
grep -q '^start librespot$' /tmp/trace
grep -q '^start shairport-sync$' /tmp/trace
test ! -e /tmp/running-squeezelite
test ! -e /tmp/mcud-presets
grep -qx 'MCUD_STANDALONE_PRESET_RPC=1' /tmp/mcud-standalone-preset-rpc
test ! -e /tmp/mcud-event-status
test ! -e /tmp/mcud-palette-push
reject '^-o$' /tmp/mcud-command
reject '^-A$' /tmp/mcud-command

: > /tmp/trace
uci -q set profile.main.mode=smarthome
/etc/init.d/profile start
test ! -e /tmp/running-librespot
test -e /tmp/running-squeezelite
test "$(grep -n '^stop librespot$' /tmp/trace | cut -d: -f1)" -lt      "$(grep -n '^start squeezelite$' /tmp/trace | cut -d: -f1)"
grep -qx 'MCUD_MA_PANEL_PRESETS=2,4' /tmp/mcud-presets
grep -qx 'MCUD_MA_EVENT_STATUS=1' /tmp/mcud-event-status
grep -qx 'MCUD_MA_PALETTE_PUSH=1' /tmp/mcud-palette-push
test ! -e /tmp/mcud-standalone-preset-rpc
printf '%s\n' 'explicit standalone/smarthome transitions: previous renderer stops first; presets only smarthome'

# Fresh standalone selection before first boot should skip the S15 renderer even
# though the final image had included and enabled it.
rm -f /tmp/fixture-uci.json
uci -q set profile.main.mode=standalone
enable_all
test -L /etc/rc.d/S15squeezelite
/etc/init.d/rcS S boot
grep -q '^start librespot$' /tmp/trace
reject '^start squeezelite$' /tmp/trace
test ! -e /tmp/mcud-presets
grep -qx 'MCUD_STANDALONE_PRESET_RPC=1' /tmp/mcud-standalone-preset-rpc
test ! -e /tmp/mcud-event-status
test ! -e /tmp/mcud-palette-push
printf '%s\n' 'standalone first boot: local service registers; no MA renderer start'

# Auto boots on MA, switches only after sustained loss/return and idle, and
# never enables housekeeping services or commits its temporary UCI state.
uci -q set profile.main.auto=1
enable_all
/etc/init.d/rcS S boot
test "$(uci -q get profile.main.mode)" = smarthome
reject '^start (librespot|uhttpd|cron)$' /tmp/trace
. /profile-auto
uci -q set mcud.main.ma_host=192.0.2.1
uci -q set squeezelite.options.server_addr=192.0.2.2
uci -q set squeezelite.options.server_port=3485
slim_available=0
nc() {
    case "$1:$2" in
        192.0.2.1:9090) printf 'players 0 0 count%%3A0\n' ;;
        192.0.2.2:3485) test "$slim_available" = 1 ;;
        *) return 1 ;;
    esac
}
if ma_reachable; then
    printf '%s\n' 'CLI availability alone must not select Smart Home' >&2
    exit 1
fi
slim_available=1
ma_reachable || exit 1
unset -f nc
# A lost MA connection can leave the last track in RAM after a daemon crash.
ubus() { printf '%s\n' "$snapshot"; }
jsonfilter() {
    python3 -c 'import json, sys
if sys.argv[1] == "-s":
    data = json.loads(sys.argv[2])
else:
    with open(sys.argv[2]) as cache:
        data = json.load(cache)
value = data.get(sys.argv[4][2:], "")
print(str(value).lower() if isinstance(value, bool) else value)' "$@"
}
snapshot='{"source":"wifi","playing":false,"ma_connected":false}'
echo closed > /tmp/pcm-status
echo '{"source":"squeeze","playing":true}' >/tmp/audiopro_meta.json
idle || { echo 'disconnected MA metadata blocked idle fallback' >&2; exit 1; }
echo 'state: RUNNING' >/tmp/pcm-status
if idle; then exit 1; fi
echo closed >/tmp/pcm-status
snapshot='{"source":"wifi","playing":false,"ma_connected":true}'
if idle; then exit 1; fi
uci -q set profile.main.mode=standalone
idle || { echo 'stale MA metadata blocked return to Smart Home' >&2; exit 1; }
echo '{"source":"spotify","playing":true}' >/tmp/audiopro_meta.json
if idle; then exit 1; fi
uci -q set profile.main.mode=smarthome
echo '{"source":"squeeze","playing":true}' >/tmp/audiopro_meta.json
snapshot='{"source":"wifi","playing":true,"ma_connected":false}'
if idle; then exit 1; fi
snapshot='{"source":"wifi","playing":false,"ma_connected":false}'
echo '{"source":"spotify","playing":true}' >/tmp/audiopro_meta.json
if idle; then exit 1; fi
rm -f /tmp/audiopro_meta.json
snapshot='{"source":"wifi"}'
if idle; then exit 1; fi
unset -f ubus jsonfilter
: > /tmp/spotify-mute
uci -q set librespot.main.mixer=c3
PLAYER_EVENT=playing /usr/bin/spotify_event_handler.sh
reject '^set_mute$' /tmp/spotify-mute
for mixer in alsa softvol ''; do
    : > /tmp/spotify-mute
    uci -q set "librespot.main.mixer=$mixer"
    PLAYER_EVENT=start /usr/bin/spotify_event_handler.sh
    grep -qx 'set_mute' /tmp/spotify-mute
done
uci -q set librespot.main.mixer=c3
reachable=0
active=0
ma_reachable() { test "$reachable" = 1; }
idle() { test "$active" = 0; }
pending=""
since=0
rm -f /tmp/commits
: > /tmp/trace
step 100
step 219
test -e /tmp/running-squeezelite
# procd can report the instance alive briefly after a stop request.
: > /tmp/async-stop-squeezelite
step 220
rm -f /tmp/async-stop-squeezelite
test ! -e /tmp/running-squeezelite
test -e /tmp/running-librespot
test "$(head -n 1 /tmp/trace)" = 'stop squeezelite'
reject '^start (uhttpd|cron)$' /tmp/trace
test -L /etc/rc.d/S15squeezelite
test ! -e /etc/rc.d/S90librespot
reachable=1
step 221
reachable=0
step 250
reachable=1
step 260
step 319
test -e /tmp/running-librespot
active=1
step 320
test -e /tmp/running-librespot
active=0
: > /tmp/trace
step 321
test ! -e /tmp/running-librespot
test -e /tmp/running-squeezelite
test "$(grep -n '^stop librespot$' /tmp/trace | cut -d: -f1)" -lt \
     "$(grep -n '^start squeezelite$' /tmp/trace | cut -d: -f1)"
test ! -e /tmp/commits
# A failed renderer stop leaves the old mode selected and never starts a rival.
reachable=0
step 400
: > /tmp/refuse-stop-squeezelite
: > /tmp/trace
if step 520; then exit 1; fi
test "$(uci -q get profile.main.mode)" = smarthome
test -e /tmp/running-squeezelite
reject '^start librespot$' /tmp/trace
rm -f /tmp/refuse-stop-squeezelite

# A manual choice made while Auto waits for the idle check wins the race.
pending=""
step 600
idle() { uci -q set profile.main.auto=0; }
: > /tmp/trace
step 720
test "$(uci -q get profile.main.mode)" = smarthome || {
    echo 'Auto switched after being disabled during the idle check' >&2
    exit 1
}
test -e /tmp/running-squeezelite
test ! -s /tmp/trace
uci -q set profile.main.auto=1
idle() { return 0; }
step 800
: > /tmp/manual-profile-on-stop-squeezelite
if step 920; then exit 1; fi
test "$(uci -q get profile.main.auto)" = 0
test "$(uci -q get profile.main.mode)" = standalone || {
    echo 'Auto rollback overwrote the manual profile choice' >&2
    exit 1
}
printf '%s\n' 'Auto: hysteresis, idle gate, renderer exclusion, failed-stop recovery, housekeeping isolation, RAM-only transitions'

"""


def put(file: Path, text: str, *, executable: bool = False) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    if executable:
        file.chmod(0o755)


def assembly(tmp: Path) -> Path:
    build = tmp / "package-build"
    put(build / "mcud", "#!/bin/sh\nexit 0\n", executable=True)
    root = tmp / "image"
    makefile = (PACKAGE / "Makefile").read_text()
    start = makefile.index("define Package/mcud/install\n")
    install_block = makefile[start : makefile.index("endef", start) + len("endef")]
    package_fixture = tmp / "install.mk"
    put(
        package_fixture,
        dedent("""\
            INSTALL_DIR := install -d -m0755
            INSTALL_BIN := install -m0755
            INSTALL_CONF := install -m0600
            """)
        + install_block
        + "\ninstall:\n\t$(call Package/mcud/install,$(DEST))\n",
    )
    subprocess.run(
        [
            "make",
            "-s",
            "-f",
            str(package_fixture),
            f"DEST={root}",
            f"PKG_BUILD_DIR={build}",
            "install",
        ],
        cwd=PACKAGE,
        check=True,
        timeout=6,
    )
    shutil.copytree(REPO / "files", root, dirs_exist_ok=True, symlinks=True)

    for target, canonical in (
        ("init.d/mcud", "mcud.init"),
        ("config/mcud", "mcud.config"),
    ):
        result = root / "etc" / target
        assert result.read_bytes() == (PACKAGE / "files" / canonical).read_bytes()
    assert stat.S_IMODE((root / "etc/init.d/mcud").stat().st_mode) == 0o755
    print("package+overlay final install: canonical mcud init and config intact")
    return root


def stale_graft(tmp: Path) -> None:
    tree = tmp / "reused-openwrt"
    for path in ("include/version.mk", "target/linux/ramips/image/mt76x8.mk"):
        put(tree / path, "")
    for pkg, marker in (
        ("sound/shairport-sync", "volume_control_profile"),
        ("sound/squeezelite", "procd_append_param"),
        ("libs/alsa-lib", "fixture"),
    ):
        put(tree / f"feeds/packages/{pkg}/files/marker", marker)
    for target in ("etc/init.d/mcud", "etc/config/mcud", "etc/config/keep_me"):
        put(tree / "files" / target, "fixture legacy data")
    subprocess.run(
        ["bash", str(REPO / "scripts/install_to_openwrt.sh"), str(tree)],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=10,
    )
    assert not (tree / "files/etc/init.d/mcud").exists()
    assert not (tree / "files/etc/config/mcud").exists()
    assert (tree / "files/etc/config/keep_me").read_text() == "fixture legacy data"
    print("reused OpenWrt tree: only the two obsolete mcud overlay paths scrubbed")


def isolated_boot(root: Path, tmp: Path, rc_common: Path) -> None:
    etc = tmp / "fixture-etc"
    shutil.copytree(root / "etc/config", etc / "config")
    (etc / "rc.d").mkdir()
    (etc / "init.d").mkdir()
    shutil.copy2(rc_common, etc / "rc.common")
    (etc / "rc.common").chmod(0o755)
    for name in ("rcS", "profile-early", "profile", "mcud", "librespot", "boot-order"):
        shutil.copy2(root / "etc/init.d" / name, etc / "init.d" / name)
    for name, order in (
        ("squeezelite", "15"),
        ("dbus", "60"),
        ("avahi-daemon", "75"),
        ("mpd", "93"),
        ("upmpdcli", "94"),
        ("shairport-sync", "99"),
        ("uhttpd", "94"),
        ("cron", "93"),
    ):
        put(
            etc / "init.d" / name,
            "#!/bin/sh /etc/rc.common\n"
            f"START={order}\nUSE_PROCD=1\n"
            "start_service() { procd_set_param command /bin/false; }\n",
            executable=True,
        )

    # The repository's rcS returns the last glob entry's status. A harmless
    # final hook avoids treating a deliberately removed final link as a failure.
    put(
        etc / "init.d/zzz-fixture-tail",
        "#!/bin/sh /etc/rc.common\nSTART=99\n",
        executable=True,
    )
    put(tmp / "lib/functions.sh", FUNCTIONS)
    put(tmp / "lib/functions/service.sh", "")
    put(tmp / "lib/functions/procd.sh", PROCD)
    put(tmp / "uci", UCI, executable=True)
    put(
        tmp / "librespot",
        '#!/bin/sh\n[ "$1" = --help ] && echo fixture\n',
        executable=True,
    )
    put(tmp / "boot-test", REPLAY)
    put(tmp / "ubus", '#!/bin/sh\necho "$3" >> /tmp/spotify-mute\n', executable=True)
    put(tmp / "audio_arbiter", "#!/bin/sh\nexit 0\n", executable=True)
    probe = (REPO / "files/usr/bin/profile-auto").read_text()
    put(
        tmp / "profile-auto",
        probe.replace("/proc/asound/card*/pcm*p/sub*/status", "/tmp/pcm-status"),
    )

    cmd = [
        "bwrap",
        "--unshare-user",
        "--uid",
        "0",
        "--gid",
        "0",
        "--unshare-pid",
        "--unshare-net",
        "--die-with-parent",
        "--ro-bind",
        "/usr",
        "/usr",
        "--tmpfs",
        "/usr/bin",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib64",
        "--ro-bind",
        str(tmp / "lib"),
        "/lib",
        "--bind",
        str(etc),
        "/etc",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/root",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
    ]
    for utility in (
        "sh",
        "python3",
        "basename",
        "rm",
        "ln",
        "readlink",
        "sed",
        "grep",
        "head",
        "cut",
        "mkdir",
        "mkfifo",
        "mktemp",
        "rmdir",
        "sleep",
    ):
        cmd += ["--ro-bind", f"/usr/bin/{utility}", f"/usr/bin/{utility}"]
    for name, destination in (
        ("uci", "/usr/bin/uci"),
        ("librespot", "/usr/bin/librespot"),
        ("boot-test", "/test"),
        ("profile-auto", "/profile-auto"),
        ("ubus", "/usr/bin/ubus"),
        ("audio_arbiter", "/usr/bin/audio_arbiter.sh"),
    ):
        cmd += ["--ro-bind", str(tmp / name), destination]
    cmd += [
        "--ro-bind",
        str(REPO / "files/usr/bin/spotify_event_handler.sh"),
        "/usr/bin/spotify_event_handler.sh",
    ]
    subprocess.run(
        cmd + ["/bin/sh", "/test"],
        check=True,
        timeout=35,
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"Usage: {sys.argv[0]} OPENWRT_23_05_RC_COMMON")
    source = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="c3-profile-") as work:
        tmp = Path(work)
        staged = assembly(tmp)
        stale_graft(tmp)
        isolated_boot(staged, tmp, source)
