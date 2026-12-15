"""Check, install or roll back the exact C3 palette bundle; no pairing-key I/O."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import NamedTemporaryFile

import c3_palette_stage as stage
import c3_volume as volume

ACTIONS = ("check", "apply", "rollback")
PROVIDER = volume.SLIM
FILES = (*stage.HELPERS, PROVIDER)
BASE_PROVIDER = stage.DEPLOYED_C3_BASELINE[PROVIDER]
CANDIDATE = {
    PROVIDER: "07e018ae4f13363a32321f47d0cc40ed3f11efbff943517907d2a635eca9ced4",
    stage.HELPERS[
        0
    ]: "626f2d0dccb59852dea139022b99d9d7c66eba9fb9a74fb41fa01e83a73089a0",
    stage.HELPERS[
        1
    ]: "d38ab7355f293721665944154c15670187e7c3afa6d99800ac31200e766611d0",
}
BACKUP_DIR = "c3-palette-rollback-v1"
BACKUP_FILE = "provider-with-volume-v2.py"
REFUSED, RESTART_UNCONFIRMED = 2, 3
ID_PATTERN = re.compile(r"[a-f0-9]{64}", re.ASCII)
START_PATTERN = re.compile(r"[0-9TZ:.-]+", re.ASCII)


@dataclass(frozen=True, slots=True)
class DiskState:
    kind: str
    provider: bytes
    helpers: dict[Path, bytes]


def expected(path: Path, digest: str) -> bytes:
    data = volume.read_regular(path)
    if volume.digest(data) != digest:
        raise ValueError(f"unexpected source digest: {path.name}")
    return data


def inspect_disk(root: Path) -> DiskState:
    for rel, digest in stage.DEPLOYED_C3_BASELINE.items():
        if rel != PROVIDER:
            expected(root / rel, digest)
    provider = volume.read_regular(root / PROVIDER)
    digest = volume.digest(provider)
    if digest not in (BASE_PROVIDER, CANDIDATE[PROVIDER]):
        raise ValueError("unexpected Squeezelite provider; leaving it untouched")
    helpers = {
        rel: expected(root / rel, CANDIDATE[rel])
        for rel in stage.HELPERS
        if os.path.lexists(root / rel)
    }
    if digest == BASE_PROVIDER and not helpers:
        kind = "volume-v2"
    elif digest == CANDIDATE[PROVIDER] and len(helpers) == len(stage.HELPERS):
        kind = "palette"
    else:
        kind = "partial"
    return DiskState(kind, provider, helpers)


def digest_bundle(bundle: dict[Path, bytes]) -> None:
    if bundle.keys() != CANDIDATE.keys():
        raise ValueError("incorrect palette staging files")
    for rel, digest in CANDIDATE.items():
        if volume.digest(bundle[rel]) != digest:
            raise ValueError(f"unverified palette staged file: {rel.name}")
        compile(bundle[rel], rel.as_posix(), "exec")


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(
    path: Path, before: bytes | None, after: bytes, mode: int, uid: int, gid: int
) -> None:
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as staged:
        staged.write(after)
        staged.flush()
        os.fchown(staged.fileno(), uid, gid)
        os.fchmod(staged.fileno(), mode)
        os.fsync(staged.fileno())
        if before is None:
            # Atomically install an absent file and fail if one appeared.
            os.link(staged.name, path, follow_symlinks=False)
        else:
            if volume.read_regular(path) != before:
                raise ValueError(f"changed during atomic stage: {path.name}")
            os.replace(staged.name, path)
    fsync_dir(path.parent)


def backup_at(data: Path, original: bytes | None) -> bytes:
    # /data is the persistent add-on bind; use a fixed private child, never a
    # stock volume backup and never copy any configuration or pairing record.
    storage = data.lstat()
    if (
        not stat.S_ISDIR(storage.st_mode)
        or storage.st_uid != os.geteuid()
        or storage.st_mode & 0o022
    ):
        raise ValueError("unsafe MA data directory")
    parent = data / BACKUP_DIR
    if original is not None and not os.path.lexists(parent):
        parent.mkdir(mode=0o700)
        fsync_dir(data)
    st = parent.lstat()
    if (
        not stat.S_ISDIR(st.st_mode)
        or stat.S_IMODE(st.st_mode) != 0o700
        or st.st_uid != os.geteuid()
    ):
        raise ValueError("unsafe palette rollback directory")
    path = parent / BACKUP_FILE
    if original is not None and not os.path.lexists(path):
        if volume.digest(original) != BASE_PROVIDER:
            raise ValueError("refusing to back up unverified provider")
        write_file(path, None, original, 0o600, os.geteuid(), os.getegid())
    st = path.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or stat.S_IMODE(st.st_mode) != 0o600
        or st.st_uid != os.geteuid()
        or st.st_nlink != 1
    ):
        raise ValueError("unsafe palette rollback file")
    return expected(path, BASE_PROVIDER)


def write_provider(root: Path, before: bytes, after: bytes) -> None:
    path = root / PROVIDER
    st = path.lstat()
    write_file(path, before, after, stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid)


def remove_helpers(root: Path, helpers: dict[Path, bytes]) -> None:
    for rel, content in helpers.items():
        path = root / rel
        if volume.read_regular(path) != content:
            raise ValueError(f"changed palette helper: {path.name}")
        path.unlink()
        fsync_dir(path.parent)


def result(kind: str, changed: bool, provider_changed: bool) -> int:
    print(
        f"C3 palette disk: {kind}; changed={int(changed)}; provider-changed={int(provider_changed)}"
    )
    return 0


def action_at(
    action: str, root: Path, data: Path, bundle: dict[Path, bytes] | None = None
) -> int:
    if action not in ACTIONS:
        raise ValueError("unknown palette action")
    if action == "apply":
        digest_bundle(bundle or {})
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(
            fd, (fcntl.LOCK_SH if action == "check" else fcntl.LOCK_EX) | fcntl.LOCK_NB
        )
        state = inspect_disk(root)
        if action == "check":
            if state.kind != "volume-v2":
                backup_at(data, None)
            result(state.kind, False, False)
            return REFUSED if state.kind == "partial" else 0
        if (action, state.kind) == ("rollback", "volume-v2"):
            return result(state.kind, False, False)
        if (action, state.kind) == ("apply", "palette"):
            backup_at(data, None)
            return result(state.kind, False, False)
        if action == "apply" and state.kind == "partial":
            raise ValueError(
                "known partial palette stage; use guarded rollback, not apply"
            )
        if action == "apply":
            assert bundle is not None
            return apply_at(root, data, state, bundle)
        return rollback_at(root, data, state)
    finally:
        os.close(fd)


def apply_at(
    root: Path, data: Path, state: DiskState, bundle: dict[Path, bytes]
) -> int:
    base = backup_at(data, state.provider)
    package = (root / PROVIDER).lstat()
    try:
        for rel in stage.HELPERS:
            write_file(
                root / rel,
                None,
                bundle[rel],
                stat.S_IMODE(package.st_mode),
                package.st_uid,
                package.st_gid,
            )
        write_provider(root, base, bundle[PROVIDER])
        if inspect_disk(root).kind != "palette":
            raise ValueError("could not verify complete palette stage")
    except (OSError, ValueError):
        # Never try to overwrite unexpected bytes. A known interrupted stage
        # has the private original and can still be rolled back explicitly.
        try:
            partial = inspect_disk(root)
            if partial.kind != "volume-v2":
                restore(root, partial, base)
                if inspect_disk(root).kind != "volume-v2":
                    raise ValueError("could not verify restored volume v2")
        except (OSError, ValueError) as err:
            raise ValueError(
                "apply interrupted; no restart, disk rollback not verified"
            ) from err
        raise
    return result("palette", True, True)


def restore(root: Path, state: DiskState, base: bytes) -> bool:
    changed = state.provider != base
    if changed:
        write_provider(root, state.provider, base)
    remove_helpers(root, state.helpers)
    return changed


def rollback_at(root: Path, data: Path, state: DiskState) -> int:
    base = backup_at(data, None)
    changed = restore(root, state, base)
    if inspect_disk(root).kind != "volume-v2":
        raise ValueError("rollback interrupted; no restart, inspect disk state")
    return result("volume-v2", True, changed)


def remote_main(action: str, bundle: dict[str, bytes] | None) -> int:
    try:
        root = volume.installed_package_root()
        return action_at(
            action,
            root,
            Path("/data"),
            {Path(k): v for k, v in bundle.items()} if bundle else None,
        )
    except (OSError, ValueError, SyntaxError, PackageNotFoundError) as err:
        print(f"C3 palette: {err}", file=sys.stderr)
        return REFUSED


def remote_program(bundle: dict[Path, bytes] | None) -> bytes:
    here = Path(__file__).resolve().parent
    modules = (
        "c3_transport",
        "c3_volume",
        "c3_preset_candidate",
        "c3_preset_install",
        "c3_palette_stage",
        "c3_palette_install",
    )
    lines = ["import sys, types"]
    for name in modules:
        file = here / (name + ".py")
        lines.extend(
            (
                f"module = types.ModuleType({name!r})",
                "sys.modules[module.__name__] = module",
                f"exec(compile({file.read_bytes()!r}, {file.name!r}, 'exec'), module.__dict__)",
            )
        )
    wire_bundle = {p.as_posix(): data for p, data in bundle.items()} if bundle else None
    lines.append(f"sys.exit(module.remote_main(sys.argv[1], {wire_bundle!r}))")
    return ("\n".join(lines) + "\n").encode()


def container_action(
    action: str,
    host: str,
    container: str,
    pin: str | None,
    bundle: dict[Path, bytes] | None,
    restart_quiet: bool,
) -> int:
    # Reuse the established strict-known-host, bounded SSH runner.
    import c3_preset_install as connection

    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", container) is None:
        raise ValueError("invalid container name")
    if action not in ACTIONS or (action == "check" and restart_quiet):
        raise ValueError("invalid palette action or restart option")
    if action != "check" and (pin is None or not ID_PATTERN.fullmatch(pin)):
        raise ValueError("mutation requires the full container ID from --check")
    spec = '{{.Id}} {{.State.Running}} {{.State.StartedAt}}{{range .Mounts}}{{if eq .Destination "/data"}} {{.Type}} {{.RW}}{{end}}{{end}}'
    inspect = ["docker", "inspect", "--type", "container", "--format", spec, container]

    def identity() -> tuple[str, str]:
        found = connection.ssh(host, inspect)
        if found.returncode:
            raise ValueError("could not identify running MA container /data bind")
        tokens = found.stdout.decode("ascii").split()
        if (
            len(tokens) != 5
            or tokens[1] != "true"
            or tokens[3:] != ["bind", "true"]
            or not ID_PATTERN.fullmatch(tokens[0])
            or not START_PATTERN.fullmatch(tokens[2])
        ):
            raise ValueError("unexpected Music Assistant container or /data bind")
        return tokens[0], tokens[2]

    confirmed, started = identity()
    if pin is not None and confirmed != pin:
        raise ValueError(
            "Music Assistant container was replaced; no operation performed"
        )
    print(f"MA container: {confirmed}")
    invoke = [
        "docker",
        "exec",
        "-i",
        confirmed,
        "/app/venv/bin/python",
        "-I",
        "-B",
        "-",
    ]
    checked = connection.ssh(host, [*invoke, action], remote_program(bundle))
    connection.relay(checked)
    if checked.returncode or not restart_quiet:
        return checked.returncode
    requested = b"palette" if action == "apply" else b"volume-v2"
    pattern = (
        rb"C3 palette disk: "
        + requested
        + rb"; changed=([01]); provider-changed=([01])"
    )
    matches = [
        match
        for line in checked.stdout.splitlines()
        if (match := re.fullmatch(pattern, line))
    ]
    if len(matches) != 1:
        raise ValueError("requested disk state unconfirmed; no restart")
    changed = matches[0].groups()
    if changed == (b"0", b"1") or (action == "apply" and changed == (b"1", b"0")):
        raise ValueError("inconsistent mutation result; no restart")
    if changed != (b"1", b"1"):
        return 0
    if identity() != (confirmed, started):
        raise ValueError(
            "Music Assistant container was replaced or restarted; no restart"
        )
    try:
        reboot = connection.ssh(host, ["docker", "restart", "--time", "10", confirmed])
        connection.relay(reboot)
        if reboot.returncode == 0 and reboot.stdout.strip() == confirmed.encode():
            print(
                "Same container restart completed; verify MA and renderer readiness separately"
            )
            return 0
    except (OSError, subprocess.SubprocessError):
        pass
    print(
        "Restart unconfirmed; current process state unknown. No retry or automatic rollback.",
        file=sys.stderr,
    )
    try:
        connection.relay(connection.ssh(host, [*invoke, "check"], remote_program(None)))
    except (OSError, subprocess.SubprocessError):
        print("Disk-only recheck unavailable.", file=sys.stderr)
    return RESTART_UNCONFIRMED


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    select = parser.add_mutually_exclusive_group(required=True)
    for action in ACTIONS:
        select.add_argument(
            "--" + action, action="store_const", const=action, dest="action"
        )
    parser.add_argument("--host", default="ha")
    parser.add_argument("--container", default="app_d5369777_music_assistant")
    parser.add_argument("--expect-container-id")
    parser.add_argument("--stage", type=Path)
    parser.add_argument(
        "--restart-quiet-window-confirmed",
        action="store_true",
        help="restart only if provider bytes changed; operator has verified all MA playback is idle",
    )
    args = parser.parse_args()
    try:
        if (args.stage is not None) != (args.action == "apply"):
            raise ValueError("exact --stage directory is required only for --apply")
        bundle = (
            {p: volume.read_regular(args.stage / p) for p in FILES}
            if args.stage
            else None
        )
        if bundle is not None:
            digest_bundle(bundle)
        return container_action(
            args.action,
            args.host,
            args.container,
            args.expect_container_id,
            bundle,
            args.restart_quiet_window_confirmed,
        )
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError) as err:
        print(f"C3 palette: {err}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())
