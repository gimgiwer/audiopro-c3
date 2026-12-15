"""Install/roll back C3 presets over an already verified transport + volume bridge."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import shlex
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import c3_preset_candidate as preset
import c3_volume as volume

TRANSPORT_STOCK = ".c3-backup"
ACTIONS = ("--check", "--apply", "--rollback")
REFUSED = 2
RESTART_FAILED = 3
VOLUME_GENERATORS = {
    volume.SLIM: volume.slim_candidate,
    volume.SPOTIFY: volume.spotify_candidate,
    volume.BACKEND: volume.backend_candidate,
}
VOLUME_ID = re.compile(
    rb'^C3_PLAYER_ID(?:\: Final)? = "(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}"$',
    re.MULTILINE,
)
VOLUME_SINK = re.compile(
    rb'^C3_SINK_PREFIX: Final = "spotify_connect_(?:[0-9a-fA-F]{2}_){5}[0-9a-fA-F]{2}"$',
    re.MULTILINE,
)


def target_volume(module: Path, stock: bytes, player_mac: str) -> bytes:
    """Derive exact volume-bridge bytes for the same MA player as the presets."""
    player_mac = preset.validated_target(player_mac)
    if volume.digest(stock) != volume.STOCK[module]:
        raise ValueError(f"unrecognized stock volume backup: {module}")
    generated = VOLUME_GENERATORS[module](stock.decode()).encode()
    if volume.digest(generated) != volume.CANDIDATE[module]:
        raise ValueError(f"unexpected volume generator result: {module}")
    pattern = VOLUME_SINK if module == volume.BACKEND else VOLUME_ID

    def change_target(match: re.Match[bytes]) -> bytes:
        tag = match.group().split(b'"', 1)[0]
        target = (
            f"spotify_connect_{player_mac.replace(':', '_')}"
            if module == volume.BACKEND
            else player_mac
        )
        return tag + f'"{target}"'.encode("ascii")

    result, count = pattern.subn(change_target, generated)
    if count != 1:
        raise ValueError(f"unrecognized volume target declaration: {module}")
    return result


def same_file(path: Path, expected: bytes, reason: str) -> None:
    if volume.read_regular(path) != expected:
        raise ValueError(f"{reason}: {path.name}")


def install(action: str, root: Path, player_mac: str) -> int:
    """Check all prerequisites and update only the one known regular player file."""
    if action not in ACTIONS:
        raise ValueError("unrecognized action")
    player_mac = preset.validated_target(player_mac)
    lock = fcntl.LOCK_SH if action == "--check" else fcntl.LOCK_EX
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Cooperates with the volume bridge's package-directory lock.
        fcntl.flock(fd, lock | fcntl.LOCK_NB)
        return _locked_install(action, root, player_mac)
    finally:
        os.close(fd)


def _locked_install(action: str, root: Path, player_mac: str) -> int:
    readonly: dict[Path, bytes] = {}
    cli = root / volume.CLI
    readonly[cli] = volume.read_regular(cli)
    if volume.digest(readonly[cli]) != volume.STOCK[volume.CLI]:
        raise ValueError("unrecognized aioslimproto CLI")
    for rel in VOLUME_GENERATORS:
        module = root / rel
        backup = module.with_name(module.name + volume.BACKUP_SUFFIX)
        readonly[backup] = volume.read_regular(backup)
        readonly[module] = target_volume(rel, readonly[backup], player_mac)
        same_file(module, readonly[module], f"expected exact volume bridge at {rel}")

    player = root / volume.TRANSPORT
    stock = player.with_name(player.name + TRANSPORT_STOCK)
    readonly[stock] = volume.read_regular(stock)
    transport = preset.target_transport(readonly[stock], player_mac)
    candidate = preset.candidate(readonly[stock], transport, player_mac)
    before = volume.read_regular(player)
    if before not in (transport, candidate):
        raise ValueError("unknown or partial preset/transport source")

    if action == "--check":
        print_disk_state(before, candidate)
        return 0 if before == candidate else 1

    after = candidate if action == "--apply" else transport
    if after != before:
        try:
            volume.replace_regular(player, before, after)
            same_file(player, after, "post-write preset check failed")
            for path, expected in readonly.items():
                same_file(path, expected, "companion file drifted during update")
        except (OSError, ValueError) as err:
            # Commit is a single atomic rename. If it happened before another
            # check failed, revert only our exact candidate (never unknown bytes).
            try:
                current = volume.read_regular(player)
                if current == after:
                    volume.replace_regular(player, after, before)
                    same_file(player, before, "restore verification failed")
                elif current != before:
                    raise ValueError("player changed concurrently; refusing overwrite")
            except (OSError, ValueError) as restore_err:
                raise ValueError(
                    f"source update failed; restore not verified: {restore_err}"
                ) from err
            raise
    print_disk_state(after, candidate)
    return 0


def print_disk_state(current: bytes, candidate: bytes) -> None:
    status = "presets" if current == candidate else "transport-only"
    print(f"C3 preset disk state: {status} {volume.digest(current)}")


def remote_main(action: str, player_mac: str) -> int:
    try:
        return install(action, volume.installed_package_root(), player_mac)
    except (OSError, ValueError, SyntaxError, PackageNotFoundError) as err:
        print(f"C3 preset: {err}", file=sys.stderr)
        return REFUSED


def remote_program() -> bytes:
    """Stream only trusted repository source; no service-side helper files."""
    here = Path(__file__).resolve().parent
    modules = ("c3_transport", "c3_volume", "c3_preset_candidate", "c3_preset_install")
    lines = ["import sys, types"]
    for name in modules:
        path = here / f"{name}.py"
        lines.extend(
            (
                f"module = types.ModuleType({name!r})",
                "sys.modules[module.__name__] = module",
                f"exec(compile({path.read_bytes()!r}, {path.name!r}, 'exec'), module.__dict__)",
            )
        )
    lines.append("sys.exit(module.remote_main(*sys.argv[1:]))")
    return ("\n".join(lines) + "\n").encode()


def ssh(
    host: str, command: list[str], payload: bytes = b""
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=5",
            "--",
            host,
            shlex.join(command),
        ],
        input=payload,
        capture_output=True,
        timeout=50,
        check=False,
    )


def relay(result: subprocess.CompletedProcess[bytes]) -> None:
    if result.stdout:
        print(result.stdout.decode(errors="replace"), end="")
    if result.stderr:
        print(result.stderr.decode(errors="replace"), end="", file=sys.stderr)


def container_action(
    action: str, player_mac: str, host: str, container: str, restart: bool
) -> int:
    player_mac = preset.validated_target(player_mac)
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", container) is None:
        raise ValueError("invalid container name")
    if action not in ACTIONS or (restart and action == "--check"):
        raise ValueError("invalid action or restart option")
    found = ssh(
        host,
        ["docker", "inspect", "--type", "container", "--format", "{{.Id}}", container],
    )
    if found.returncode:
        relay(found)
        raise ValueError("could not identify the Music Assistant container")
    identity = found.stdout.strip().decode("ascii")
    if re.fullmatch(r"[0-9a-f]{64}", identity) is None:
        raise ValueError("unexpected container ID")
    command = ["docker", "exec", "-i", identity, "/app/venv/bin/python", "-B", "-"]
    program = remote_program()
    result = ssh(host, [*command, action, player_mac], program)
    relay(result)
    if result.returncode or not restart:
        return result.returncode
    expected_status = (
        b"C3 preset disk state: presets "
        if action == "--apply"
        else b"C3 preset disk state: transport-only "
    )
    if not any(
        re.fullmatch(expected_status + rb"[0-9a-f]{64}", line)
        for line in result.stdout.splitlines()
    ):
        raise ValueError(
            "installer did not confirm the requested disk state; no restart"
        )

    try:
        restarted = ssh(host, ["docker", "restart", identity])
        relay(restarted)
        if restarted.returncode == 0:
            return 0
    except (OSError, subprocess.SubprocessError) as err:
        print(f"C3 preset: {err}", file=sys.stderr)
    print(
        "C3 preset: restart not confirmed; running code is unknown. "
        "Checking disk only on the same container; no retry or automatic rollback.",
        file=sys.stderr,
    )
    try:
        relay(ssh(host, [*command, "--check", player_mac], program))
    except (OSError, subprocess.SubprocessError) as err:
        print(f"C3 preset: disk recheck failed ({type(err).__name__})", file=sys.stderr)
    return RESTART_FAILED


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    for option in ACTIONS:
        action.add_argument(option, action="store_const", const=option, dest="action")
    parser.add_argument("--player-mac", required=True, help="exact direct MA player ID")
    parser.add_argument(
        "--restart", action="store_true", help="explicitly restart the same Docker ID"
    )
    parser.add_argument("--host", default=os.environ.get("HA_HOST", "ha"))
    parser.add_argument(
        "--container",
        default=os.environ.get("CONTAINER", "app_d5369777_music_assistant"),
    )
    args = parser.parse_args()
    try:
        return container_action(
            args.action, args.player_mac, args.host, args.container, args.restart
        )
    except subprocess.SubprocessError as err:
        print(
            f"C3 preset: SSH/Docker communication failed ({type(err).__name__})",
            file=sys.stderr,
        )
        return REFUSED
    except (OSError, ValueError, SyntaxError) as err:
        print(f"C3 preset: {err}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())
