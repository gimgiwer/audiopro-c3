"""Install or roll back the exact event-status extension over the existing MA palette stack."""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from urllib.parse import unquote

import c3_palette_install as palette
import c3_palette_stage as palette_stage
import c3_status_lms as lms
import c3_status_stage as stage
import c3_volume as volume

PROVIDER, BASE = volume.SLIM, palette.CANDIDATE[volume.SLIM]
DEFECTIVE_PROVIDER = "bed4297ec5801a6b391fb2c19e3a77433029699f548bbdc6b85a19f3d218ff83"
STAGE = {
    PROVIDER: "0c585f8f4fec5d270cf009308a8c4fde5ecfc7d99546940e796747a6be14a858",
    stage.HELPER: "41ad4080f509c83c6583297e947dc7f8784e2b7aa93ffce0b915877c393ddf13",
}
FILES = (*palette_stage.DEPLOYED_C3_BASELINE, *palette_stage.HELPERS)
OLD_RUST = "e3a5e71d994032041c3644765db2c042fabb8127988dc9699d04f007c7ec4f1c"
EVENT_RUST = "2064c5948b044f8e1a1a57f2ead9bb1faa85b79730d954644468b9956f86c5a3"
C3_INIT = "271e28d22a8deced324e8ef4fcf519ad8d548f5865b362bd04d033925ca802f8"
EVENT_INIT = "63451901681bf96b0958b6238fad89dd3abe8df5c8d2dad6323a22e34aa6bee5"
BACKUP_DIR, BACKUP_FILE = "c3-status-rollback-v1", "provider-with-palette.py"
ACTIONS = ("check", "apply", "rollback")
PLAYER = re.compile(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}", re.ASCII)


@dataclass(frozen=True, slots=True)
class State:
    kind: str
    provider: bytes
    helper: bytes | None
    selector: bool


def canonical(mac: str, peer: str) -> tuple[str, str]:
    if not PLAYER.fullmatch(mac):
        raise ValueError("Invalid direct C3 identity")
    mac_bytes = bytes.fromhex(mac.replace(":", ""))
    addr = ipaddress.IPv4Address(peer)
    if (
        not any(mac_bytes)
        or mac_bytes[0] & 1
        or addr.is_unspecified
        or addr.is_multicast
        or addr.is_loopback
    ):
        raise ValueError("Invalid direct C3 identity or peer")
    return mac, str(addr)


def assert_target(provider: bytes, mac: str) -> None:
    target = re.findall(rb'^C3_PLAYER_ID = "([a-f0-9:]{17})"$', provider, re.MULTILINE)
    if target != [mac.encode("ascii")]:
        raise ValueError("Selected device is not the installed C3 volume target")


def private_directory(path: Path, *, private: bool = False) -> None:
    meta = path.lstat()
    if (
        not stat.S_ISDIR(meta.st_mode)
        or meta.st_uid != os.geteuid()
        or (
            stat.S_IMODE(meta.st_mode) != 0o700
            if private
            else bool(meta.st_mode & 0o022)
        )
    ):
        raise ValueError("Unsafe status data/backup directory")


def backup_at(data: Path, base: bytes | None) -> bytes:
    private_directory(data)
    dest = data / BACKUP_DIR
    if base is not None and not os.path.lexists(dest):
        dest.mkdir(mode=0o700)
        palette.fsync_dir(data)
    private_directory(dest, private=True)
    path = dest / BACKUP_FILE
    if base is not None and not os.path.lexists(path):
        if volume.digest(base) != BASE:
            raise ValueError("Invalid previous palette provider backup")
        palette.write_file(path, None, base, 0o600, os.geteuid(), os.getegid())
    st = path.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or stat.S_IMODE(st.st_mode) != 0o600
        or st.st_uid != os.geteuid()
        or st.st_nlink != 1
    ):
        raise ValueError("Unsafe previous provider backup")
    return palette.expected(path, BASE)


def disk(root: Path, data: Path, mac: str) -> State:
    private_directory(data)
    for path in FILES:
        if path != PROVIDER:
            sha = palette.CANDIDATE.get(
                path, palette_stage.DEPLOYED_C3_BASELINE.get(path)
            )
            assert sha is not None
            palette.expected(root / path, sha)
    # Verify the original volume-v2 rollback without ever reading the palette PSK.
    palette.backup_at(data, None)
    active = volume.read_regular(root / PROVIDER)
    sha = volume.digest(active)
    if sha not in (BASE, DEFECTIVE_PROVIDER, STAGE[PROVIDER]):
        raise ValueError("Unrecognized Squeezelite provider bytes")
    assert_target(active, mac)
    h = root / stage.HELPER
    helper = palette.expected(h, STAGE[stage.HELPER]) if os.path.lexists(h) else None
    has_selection = os.path.lexists(data / lms.PLAYER_FILE)
    if has_selection and lms.selected(data) != mac:
        raise ValueError("Different existing status selector; not touched")
    if sha == BASE and helper is None and not has_selection:
        kind = "palette"
    elif (
        helper is not None
        and has_selection
        and sha in (DEFECTIVE_PROVIDER, STAGE[PROVIDER])
    ):
        kind = "defective-events" if sha == DEFECTIVE_PROVIDER else "events"
    else:
        kind = "partial"
    parent = data / BACKUP_DIR
    if kind != "palette" or os.path.lexists(parent / BACKUP_FILE):
        backup_at(data, None)
    elif os.path.lexists(parent):
        private_directory(parent, private=True)
        if any(parent.iterdir()):
            raise ValueError("Unknown entries in status rollback directory")
    return State(kind, active, helper, has_selection)


def validate_bundle(bundle: dict[Path, bytes]) -> None:
    if bundle.keys() != STAGE.keys():
        raise ValueError("Expected exactly status provider and helper staged files")
    for rel, content in bundle.items():
        if volume.digest(content) != STAGE[rel]:
            raise ValueError(f"Status stage digest mismatch: {rel.name}")
        compile(content, str(rel), "exec")


def restore(root: Path, data: Path, mac: str, seen: State, original: bytes) -> bool:
    changed = seen.provider != original or seen.selector
    if seen.selector:
        if lms.selected(data) != mac:
            raise ValueError("Status selector changed before rollback")
        (data / lms.PLAYER_FILE).unlink()
        palette.fsync_dir(data)
    if seen.provider != original:
        palette.write_provider(root, seen.provider, original)
    if seen.helper is not None:
        palette.remove_helpers(root, {stage.HELPER: seen.helper})
    if disk(root, data, mac).kind != "palette":
        raise ValueError("Status rollback not verified")
    return changed


def result(kind: str, changed: bool, reload: bool) -> int:
    print(f"C3 status disk: {kind}; changed={int(changed)}; reload={int(reload)}")
    return 2 if kind in ("partial", "defective-events") else 0


def action_at(
    op: str,
    root: Path,
    data: Path,
    mac: str,
    bundle: dict[Path, bytes] | None,
    quiet_gate: Callable[[], None],
) -> int:
    if op not in ACTIONS:
        raise ValueError("Unrecognized C3 status action")
    if op == "apply":
        validate_bundle(bundle or {})
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(
            fd, (fcntl.LOCK_SH if op == "check" else fcntl.LOCK_EX) | fcntl.LOCK_NB
        )
        seen = disk(root, data, mac)
        if op == "check" or (op, seen.kind) in (
            ("apply", "events"),
            ("rollback", "palette"),
        ):
            return result(seen.kind, False, False)
        quiet_gate()
        if op == "rollback":
            needs_reload = restore(root, data, mac, seen, backup_at(data, None))
            return result("palette", True, needs_reload)
        if seen.kind == "defective-events" and bundle is not None:
            # The legacy helper and selector are already verified, as are the
            # original palette rollback and all transport/volume companions.
            # Replace only the broken startup host; never rewrite or back it up
            # in place of the known-good palette predecessor.
            try:
                palette.write_provider(root, seen.provider, bundle[PROVIDER])
                if disk(root, data, mac).kind != "events":
                    raise ValueError("Status startup repair verification refused")
            except (OSError, ValueError) as err:
                raise ValueError(
                    "Startup repair unconfirmed; inspect or roll back; no restart"
                ) from err
            return result("events", True, True)
        if seen.kind != "palette" or bundle is None:
            raise ValueError("Known partial state: use rollback, not apply")
        previous = backup_at(data, seen.provider)
        package = (root / PROVIDER).lstat()
        try:
            helper = root / stage.HELPER
            palette.write_file(
                helper,
                None,
                bundle[stage.HELPER],
                stat.S_IMODE(package.st_mode),
                package.st_uid,
                package.st_gid,
            )
            palette.write_provider(root, previous, bundle[PROVIDER])
            # Selector last. A mid-install provider start cannot opt in too early.
            palette.write_file(
                data / lms.PLAYER_FILE,
                None,
                (mac + "\n").encode("ascii"),
                0o600,
                os.geteuid(),
                os.getegid(),
            )
            if disk(root, data, mac).kind != "events":
                raise ValueError("Status stage verification refused")
        except (OSError, ValueError):
            try:
                restore(root, data, mac, disk(root, data, mac), previous)
            except (OSError, ValueError) as err:
                raise ValueError(
                    "Apply interrupted; exact disk rollback unverified; no restart"
                ) from err
            raise
        return result("events", True, True)
    finally:
        os.close(fd)


def _read_cli(line: str) -> list[str]:
    with (
        socket.create_connection(("127.0.0.1", 9090), timeout=2) as so,
        so.makefile("rb") as f,
    ):
        so.sendall((line + "\n").encode("ascii"))
        raw = f.readline(32769)
    if not raw.endswith(b"\n") or len(raw) > 32768:
        raise ValueError("Unverified LMS reply framing")
    return [unquote(x) for x in raw.decode("ascii").rstrip("\r\n").split(" ")]


def _fields(tokens: list[str]) -> dict[str, str]:
    return dict(token.split(":", 1) for token in tokens if ":" in token)


def native_peers(mac: str, address: str, *, idle: bool) -> None:
    tokens = _read_cli("players 0 64")
    if tokens[:3] != ["players", "0", "64"]:
        raise ValueError("Unexpected LMS players reply")
    rows: list[dict[str, str]] = []
    for x in tokens[3:]:
        if x.startswith("playerindex:"):
            rows.append({})
        if rows and ":" in x:
            key, val = x.split(":", 1)
            rows[-1][key] = val
    if not 0 < len(rows) < 64 or _fields(tokens[3:4]).get("count") != str(len(rows)):
        raise ValueError("Incomplete LMS device list")
    selected = [x for x in rows if x.get("playerid") == mac]
    if (
        len(selected) != 1
        or selected[0].get("connected") != "1"
        or selected[0].get("ip") != address
    ):
        raise ValueError("Selected C3 is not connected from the pinned peer")
    if not idle:
        return
    for row in rows:
        if row.get("connected") != "1":
            continue
        candidate = row.get("playerid", "")
        if not PLAYER.fullmatch(candidate):
            raise ValueError("Unknown local LMS player state")
        response = _read_cli(f"{candidate} status - 0 tags:")
        if response[:4] != [candidate, "status", "-", "0"]:
            raise ValueError("Unexpected LMS status reply")
        state = _fields(response[4:])
        if state.get("player_connected") != "1" or state.get("power") not in ("0", "1"):
            raise ValueError("Unverified local LMS player state")
        if row.get("isplaying") != "0" or (
            state["power"] == "1" and state.get("mode") != "stop"
        ):
            raise ValueError(
                "Connected LMS player active or paused; no modification/restart"
            )


SOLOIST_STORAGE = Path("/data/spotify_connect")
SOLOIST_BINARY = Path("/data/soloist/soloist")
SOLOIST_RESTRICTED_SHA = (
    "8fdf5987812d32a707b977ff720b3883ac3112162f4c469b5341ebfe07d85c44"
)


@dataclass(frozen=True, slots=True, repr=False)
class _RestrictedSoloist:
    # argv may carry the Spotify key; never include it in repr/diagnostics.
    proc: Path
    start: int
    cmdline: bytes

    def unchanged(self) -> None:
        if (
            _proc_start(self.proc) != self.start
            or self.proc.joinpath("comm").read_text().strip() != "soloist"
            or self.proc.joinpath("cmdline").read_bytes() != self.cmdline
            or _proc_start(self.proc) != self.start
        ):
            raise ValueError("Soloist process generation changed during status check")


def _proc_start(proc: Path) -> int:
    # /proc/PID/stat field 22; the parenthesized comm may itself contain spaces.
    prefix, end, tail = proc.joinpath("stat").read_text().rpartition(") ")
    fields = tail.split()
    if not end or not prefix.startswith(proc.name + " (") or len(fields) <= 19:
        raise ValueError("Unverified Soloist process generation")
    if not fields[19].isascii() or not fields[19].isdecimal():
        raise ValueError("Unverified Soloist process generation")
    return int(fields[19])


def _binary_info(info: os.stat_result) -> tuple[int, ...]:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
        or not info.st_mode & stat.S_IXUSR
    ):
        raise ValueError("Unsafe installed Soloist executable")
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _restricted_binary() -> tuple[int, ...]:
    if SOLOIST_BINARY.resolve(strict=True) != SOLOIST_BINARY:
        raise ValueError("Noncanonical installed Soloist executable")
    fd = os.open(SOLOIST_BINARY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as binary:
        info = _binary_info(os.fstat(binary.fileno()))
        if hashlib.file_digest(binary, "sha256").hexdigest() != SOLOIST_RESTRICTED_SHA:
            raise ValueError("Unrecognized Soloist executable with restricted procfs")
        if _binary_info(SOLOIST_BINARY.lstat()) != info:
            raise ValueError("Installed Soloist executable changed during verification")
    return info


def _below(raw: str, root: Path) -> Path:
    path = Path(raw)
    if (
        not raw
        or not path.is_absolute()
        or str(path) != raw
        or ".." in path.parts
        or not path.is_relative_to(root)
        or path == root
    ):
        raise ValueError("Unverified Soloist absolute path")
    return path


def _crash_path(args: list[str], key: str) -> Path:
    # The shipped crashpad child uses equals syntax only, once for each key.
    values = [arg.removeprefix(key + "=") for arg in args if arg.startswith(key + "=")]
    if key in args or len(values) != 1:
        raise ValueError("Unverified Soloist crash reporter arguments")
    return _below(values[0], SOLOIST_STORAGE)


def _restricted_direct_args(args: list[str]) -> bool:
    if "--type=crashpad-handler" in args[1:]:
        # Already checked by soloist_daemons, including exact owner association.
        return True
    flags = args[1:]
    if flags.count("--ws") != 1 or any(
        arg.startswith(("--ws=", "--data-dir=")) for arg in flags
    ):
        return False
    return flags[flags.index("--ws") + 1 :][:1] == ["127.0.0.1:0"]


def soloist_daemons(records: list[list[str]]) -> tuple[tuple[Path, Path], ...]:
    """Classify the full inventory before excluding only owned crash handlers."""
    daemons: list[tuple[Path, Path]] = []
    crash_reporters: list[tuple[Path, Path]] = []
    for args in records:
        if not args:
            raise ValueError("Unverified live Soloist daemon")
        exe = _below(args[0], Path("/data"))
        if exe.name != "soloist":
            raise ValueError("Unverified Soloist executable")
        rest = args[1:]
        process_type = [
            arg for arg in rest if arg == "--type" or arg.startswith("--type=")
        ]
        if process_type:
            if process_type != ["--type=crashpad-handler"] or any(
                arg in ("--ws", "--data-dir")
                or arg.startswith(("--ws=", "--data-dir="))
                for arg in rest
            ):
                raise ValueError("Unverified Soloist crash reporter role")
            database = _crash_path(rest, "--database")
            metrics = _crash_path(rest, "--metrics-dir")
            if database != metrics or database.parts[-2:] != (
                "soloist-data",
                "crashpad",
            ):
                raise ValueError("Unverified Soloist crash reporter storage")
            crash_reporters.append((exe, database))
            continue
        if rest.count("--data-dir") != 1 or "--ws" not in rest:
            raise ValueError("Unverified live Soloist daemon")
        index = rest.index("--data-dir") + 1
        if index >= len(rest):
            raise ValueError("Unverified live Soloist daemon data directory")
        data = _below(rest[index], SOLOIST_STORAGE)
        daemons.append((exe, data))
    owners = {(exe, data / "crashpad") for exe, data in daemons}
    if any(reporter not in owners for reporter in crash_reporters):
        raise ValueError("Unverified Soloist crash reporter ownership")
    return tuple(daemons)


def _soloist_processes(
    proc_root: Path = Path("/proc"),
) -> tuple[list[list[str]], list[_RestrictedSoloist]]:
    records = []
    restricted = []
    for proc in proc_root.glob("[0-9]*/comm"):
        try:
            if proc.read_text().strip() != "soloist":
                continue
            cmdline = proc.with_name("cmdline").read_bytes()
            args = cmdline.decode().rstrip("\0").split("\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        if not args[0]:
            raise ValueError("Unverified live Soloist process executable")
        try:
            executable = proc.with_name("exe").stat()
        except PermissionError as err:
            # Only actual kernel EACCES for this proc link, not an inaccessible
            # argv path, EPERM, a mismatching inode or a missing executable.
            if err.errno != errno.EACCES or args[0] != str(SOLOIST_BINARY):
                raise ValueError("Unverified restricted Soloist process") from err
            process = _RestrictedSoloist(proc.parent, _proc_start(proc.parent), cmdline)
            process.unchanged()
            restricted.append(process)
        except (FileNotFoundError, ProcessLookupError) as err:
            if not proc.is_file():
                continue
            raise ValueError("Unverified live Soloist process executable") from err
        else:
            try:
                matches = os.path.samestat(executable, Path(args[0]).stat())
            except (FileNotFoundError, ProcessLookupError) as err:
                if not proc.is_file():
                    continue
                raise ValueError("Unverified live Soloist process executable") from err
            if not matches:
                raise ValueError("Unverified live Soloist process executable")
        records.append(args)
    return records, restricted


def spotify_idle(mac: str) -> None:
    selected = "spotify_connect_" + mac.replace(":", "_")
    records, restricted = _soloist_processes()
    daemons = soloist_daemons(records)
    if sum(data.parent.name == selected for _, data in daemons) != 1:
        raise ValueError("Direct C3 Soloist state unverified")
    binary = None
    if restricted:
        # All actual Soloist daemons still answer the native read-only status
        # call for their own exact runtime directory, with no skipped player.
        if (
            len({data for _, data in daemons}) != len(daemons)
            or any(not _restricted_direct_args(args) for args in records)
            or any(
                exe != SOLOIST_BINARY
                or data.name != "soloist-data"
                or data.parent.parent != SOLOIST_STORAGE
                or data.resolve(strict=True) != data
                for exe, data in daemons
            )
        ):
            raise ValueError("Unverified restricted Soloist instance directories")
        binary = _restricted_binary()
        for process in restricted:
            process.unchanged()
    for exe, data in daemons:
        reply = subprocess.run(
            [str(exe), "ctl", "now", "--json", "--data-dir", str(data)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3,
        )
        event = json.loads(reply.stdout)
        if (
            not isinstance(event, dict)
            or event.get("is_active") is not False
            or event.get("status") in ("playing", "buffering")
        ):
            raise ValueError("Spotify Connect still active, including if paused")
    if restricted:
        for process in restricted:
            process.unchanged()
        if _binary_info(SOLOIST_BINARY.lstat()) != binary:
            raise ValueError("Installed Soloist executable changed during status check")


def remote_main(op: str, mac: str, peer: str, staged: dict[str, bytes] | None) -> int:
    try:
        canonical(mac, peer)
        root = volume.installed_package_root()
        data = Path("/data")
        if op.startswith(("idle-", "ready-")):
            phase, requested = op.split("-", 1)
            if (
                requested not in ("events", "palette")
                or disk(root, data, mac).kind != requested
            ):
                raise ValueError("Requested status disk state no longer verified")
            if phase == "ready":
                loader = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with loader.open("http://127.0.0.1:8095/", timeout=3) as reply:
                    if reply.status != 200:
                        raise ValueError("MA HTTP not ready")
            native_peers(mac, peer, idle=phase == "idle")
            if phase == "idle":
                spotify_idle(mac)
            return 0
        native_peers(mac, peer, idle=False)

        def guard():
            native_peers(mac, peer, idle=True)
            spotify_idle(mac)

        bundle = (
            {Path(key): content for key, content in staged.items()} if staged else None
        )
        return action_at(op, root, data, mac, bundle, guard)
    except (
        OSError,
        ValueError,
        SyntaxError,
        subprocess.SubprocessError,
        PackageNotFoundError,
    ) as err:
        print(
            f"C3 status: {err if isinstance(err, ValueError) else type(err).__name__}",
            file=sys.stderr,
        )
        return 2


def program(bundle: dict[Path, bytes] | None) -> bytes:
    here = Path(__file__).resolve().parent
    names = (
        "c3_transport",
        "c3_volume",
        "c3_preset_candidate",
        "c3_preset_install",
        "c3_palette_stage",
        "c3_palette_install",
        "c3_status_lms",
        "c3_status_stage",
        "c3_status_install",
    )
    lines = ["import sys, types"]
    for name in names:
        file = here / (name + ".py")
        lines.extend(
            (
                f"module = types.ModuleType({name!r})",
                "sys.modules[module.__name__] = module",
                f"exec(compile({file.read_bytes()!r}, {file.name!r}, 'exec'), module.__dict__)",
            )
        )
    blob = {p.as_posix(): data for p, data in bundle.items()} if bundle else None
    lines.append(f"sys.exit(module.remote_main(*sys.argv[1:], {blob!r}))")
    return ("\n".join(lines) + "\n").encode()


C3_PROBE = r"""
set -efu
want=$1
probe=$2
ip -4 addr show | awk -v ip="$want" '$1=="inet" {split($2,n,"/");if(n[1]==ip)c++} END{exit c!=1}' || exit 11
set -- $(pidof mcud)
[ "$#" = 1 ] || exit 12
case "$1" in ''|*[!0-9]*) exit 12;; esac
p=/proc/$1
[ -r "$p/cmdline" ] && [ -r "$p/environ" ] || exit 12
tr '\000' '\n' <"$p/cmdline" | grep -Fxq -- -o || exit 12
sha=$(sha256sum "$p/exe" | awk 'NR==1 {print $1}')
init=$(sha256sum /etc/init.d/mcud | awk 'NR==1 {print $1}')
events=0
if tr '\000' '\n' <"$p/environ" | grep -Fxq 'MCUD_MA_EVENT_STATUS=1'; then events=1; fi
if [ "$probe" = idle ]; then
  set +f
  seen=0
  for f in /proc/asound/card*/pcm*p/sub*/status; do
     [ -r "$f" ] || continue
     seen=1
     [ "$(head -n1 "$f")" = closed ] || exit 13
  done
  [ "$seen" = 1 ] || exit 13
fi
feed=$(ubus -t 2 call mcud status '{}' | jsonfilter -e '@.ma_status_feed' || true)
case "$feed" in events|waiting|legacy) ;; '') feed=-;; *) exit 14;; esac
printf '%s %s %s %s\n' "$sha" "$init" "$events" "$feed"
"""


class GenerationChanged(ValueError):
    pass


def container_generation(
    host: str, container: str, expected: str | None
) -> tuple[str, datetime, int]:
    import c3_preset_install as ssh

    spec = '{{.Id}} {{.State.Running}} {{.State.StartedAt}}{{range .Mounts}}{{if eq .Destination "/data"}} {{.Type}} {{.RW}}{{end}}{{end}}'
    answer = ssh.ssh(
        host, ["docker", "inspect", "--type", "container", "--format", spec, container]
    )
    tokens = answer.stdout.decode("ascii").split()
    if answer.returncode:
        raise ValueError("MA container inspect failed")
    if (
        len(tokens) != 5
        or tokens[3:] != ["bind", "true"]
        or not palette.ID_PATTERN.fullmatch(tokens[0])
        or (expected is not None and tokens[0] != expected)
    ):
        raise GenerationChanged("Pinned MA container or /data bind changed")
    m = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z", tokens[2]
    )
    if tokens[1] != "true" or m is None:
        raise ValueError("MA container is not in verified running generation")
    return (
        tokens[0],
        datetime.fromisoformat(m[1] + "+00:00"),
        int((m[2] or "0").ljust(9, "0")),
    )


def c3_gate(host: str, address: str, *, op: str, idle: bool) -> str:
    import c3_preset_install as ssh

    answer = ssh.ssh(
        host, ["sh", "-c", C3_PROBE, "c3-status", address, "idle" if idle else "check"]
    )
    fields = answer.stdout.decode("ascii").split()
    if (
        answer.returncode
        or len(fields) != 4
        or fields[0] not in (OLD_RUST, EVENT_RUST)
        or fields[1] not in (C3_INIT, EVENT_INIT)
        or fields[2] not in ("0", "1")
        or (
            fields[2] == "1"
            and (
                fields[0] != EVENT_RUST
                or fields[1] != EVENT_INIT
                or fields[3] not in ("waiting", "events")
            )
        )
        or (fields[2] == "0" and fields[3] not in ("-", "legacy"))
    ):
        raise ValueError(
            "C3 MAC peer, exact Rust/init, operating mode or PCM gate refused"
        )
    if op == "rollback" and fields[2] != "0":
        raise ValueError(
            "Disable the event-only client on C3 before rolling back its server"
        )
    return (
        f"event-opt-in; runtime feed={fields[3]}"
        if fields[2] == "1"
        else "legacy (server will remain unused)"
    )


def wait_restart(
    host: str, container: str, before: tuple, ready: Callable[[], bool]
) -> bool:
    import c3_preset_install as ssh

    if container_generation(host, container, before[0]) != before:
        raise GenerationChanged("MA generation changed before any scheduled restart")
    try:
        # CLI output and timeout can be ambiguous; verify StartedAt instead.
        ssh.ssh(host, ["docker", "restart", "--timeout", "10", before[0]])
    except (OSError, subprocess.SubprocessError):
        pass
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        try:
            current = container_generation(host, container, before[0])
            if current > before and ready():
                return True
        except GenerationChanged:
            raise
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    return False


def main() -> int:
    import c3_preset_install as ssh

    parser = argparse.ArgumentParser(description=__doc__)
    ac = parser.add_mutually_exclusive_group(required=True)
    for op in ACTIONS:
        ac.add_argument("--" + op, dest="action", action="store_const", const=op)
    parser.add_argument("--host", default="ha")
    parser.add_argument("--c3-host", default="audiopro")
    parser.add_argument("--container", default="app_d5369777_music_assistant")
    parser.add_argument("--expect-container-id")
    parser.add_argument("--player-mac", required=True)
    parser.add_argument("--expect-c3-peer", required=True)
    parser.add_argument("--stage", type=Path)
    parser.add_argument(
        "--paired-rust", type=Path, help="exact tested opt-in Rust C3 ELF"
    )
    parser.add_argument("--owner-opt-in", action="store_true")
    parser.add_argument("--quiet-window-confirmed", action="store_true")
    parser.add_argument("--restart", action="store_true")
    args = parser.parse_args()
    try:
        mac, peer = canonical(args.player_mac, args.expect_c3_peer)
        for name in (args.host, args.c3_host, args.container):
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
                raise ValueError("Invalid SSH alias or container")
        if args.action != "check" and (
            not args.quiet_window_confirmed
            or not args.expect_container_id
            or not palette.ID_PATTERN.fullmatch(args.expect_container_id)
        ):
            raise ValueError(
                "A full same-container pin and owner-confirmed quiet for all MA audio are required"
            )
        if args.action != "apply" and (
            args.stage is not None or args.paired_rust is not None or args.owner_opt_in
        ):
            raise ValueError("Stage, paired Rust and opt-in are apply-only")
        if args.action == "check" and args.restart:
            raise ValueError("Read-only check cannot restart")
        bundle = None
        if args.action == "apply":
            if not args.owner_opt_in or args.stage is None or args.paired_rust is None:
                raise ValueError(
                    "Explicit owner opt-in, exact MA stage and compatible Rust ELF required"
                )
            palette.expected(args.paired_rust, EVENT_RUST)
            bundle = {path: volume.read_regular(args.stage / path) for path in STAGE}
            validate_bundle(bundle)
        before = container_generation(
            args.host, args.container, args.expect_container_id
        )
        reader = c3_gate(
            args.c3_host, peer, op=args.action, idle=args.action != "check"
        )
        print(f"MA container: {before[0]}; C3 support: {reader}")

        def remote(op, payload=None):
            return ssh.ssh(
                args.host,
                [
                    "docker",
                    "exec",
                    "-i",
                    before[0],
                    "/app/venv/bin/python",
                    "-I",
                    "-B",
                    "-",
                    op,
                    mac,
                    peer,
                ],
                program(payload),
            )

        if container_generation(args.host, args.container, before[0]) != before:
            raise GenerationChanged("MA restarted during preflight")
        checked = remote(args.action, bundle)
        if checked.stdout:
            print(checked.stdout.decode(errors="replace"), end="")
        if checked.returncode:
            if checked.stderr:
                print(checked.stderr.decode(errors="replace"), end="", file=sys.stderr)
            return checked.returncode
        if not args.restart:
            return 0
        want = b"events" if args.action == "apply" else b"palette"
        flags = [
            m.groups()
            for row in checked.stdout.splitlines()
            if (
                m := re.fullmatch(
                    rb"C3 status disk: " + want + rb"; changed=([01]); reload=([01])",
                    row,
                )
            )
        ]
        if len(flags) != 1 or flags[0] == (b"0", b"1"):
            raise ValueError("Requested disk state unconfirmed; no restart")
        if flags[0] != (b"1", b"1"):
            return 0
        c3_gate(args.c3_host, peer, op=args.action, idle=True)
        if remote("idle-" + want.decode()).returncode:
            raise ValueError(
                "Playing/paused session or peer unverified after staging; no restart"
            )
        if not wait_restart(
            args.host,
            args.container,
            before,
            lambda: remote("ready-" + want.decode()).returncode == 0,
        ):
            print(
                "Same-ID MA restart/HTTP+C3 peer not proven. No retry; inspect read-only.",
                file=sys.stderr,
            )
            return 3
        live_mode = c3_gate(args.c3_host, peer, op=args.action, idle=False)
        print(
            f"One same-ID MA restart, HTTP, exact disk state and C3 peer verified; C3: {live_mode}"
        )
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(
            f"C3 status: {err if isinstance(err, ValueError) else type(err).__name__}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
