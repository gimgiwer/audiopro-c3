"""Install/roll back C3 palette push over its corrected, running status stack."""

from __future__ import annotations

import argparse
import fcntl
import hmac
import os
import re
import stat
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import TYPE_CHECKING

import c3_palette_install as palette
import c3_palette_lms
import c3_palette_push_stage as stage
import c3_preset_install as ssh
import c3_status_install as status
import c3_volume as volume

if TYPE_CHECKING:
    from collections.abc import Callable

PROVIDER, HELPER = stage.PROVIDER, stage.HELPER
BASE = status.STAGE[PROVIDER]
STAGE = {
    PROVIDER: "16060a8fc32fc6ec62c91982550bb2e0e0690f78be3901305b0f33ac3457f8e7",
    HELPER: "6fdfb473886aec65ba2e89361f132e854e2af3c959a11bfbae8b4e10941d42d6",
}
C3_PUSH_PAIR = (
    "32b988046900382a1c06019824c47ef78931046c9a2cb67ee05c5c71007ff15c",
    "94d49b94deb2975db350eca54a28e4316f506bd5f3941744fe31e770f7c4f3fa",
)
BACKUP = "c3-palette-push-rollback-v2"
ORIGINAL = "provider-with-status.py"
ENROLLMENT = "owned-pair.sha256"
PAIR = c3_palette_lms.PAIR_NAME
OPERATIONS = ("check", "apply", "rollback", "revoke-enrollment")
VERSION_LINE = b"MA 2.10.16, aioslimproto 3.2.3\n"
RECEIPT = re.compile(
    re.escape(VERSION_LINE)
    + rb"C3 palette push disk: (events|push|partial); changed=([01]); reload=([01]); paired=([01])\n"
)


@dataclass(frozen=True, slots=True, repr=False)
class Disk:
    kind: str
    provider: bytes
    helper: bytes | None
    enrollment: bytes | None
    paired: bool


def _private(path: Path, size: int) -> bytes:
    fd = os.open(path, c3_palette_lms.PRIVATE_OPEN)
    with os.fdopen(fd, "rb") as file:
        st = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or stat.S_IMODE(st.st_mode) != 0o600
            or st.st_uid != os.geteuid()
            or st.st_nlink != 1
            or st.st_size != size
        ):
            raise ValueError(f"Unsafe private palette file: {path.name}")
        result = file.read(size + 1)
        now = path.lstat()
        if len(result) != size or (now.st_dev, now.st_ino, now.st_ctime_ns) != (
            st.st_dev,
            st.st_ino,
            st.st_ctime_ns,
        ):
            raise ValueError(f"Private palette file changed: {path.name}")
        return result


def backup(data: Path, original: bytes | None = None) -> bytes:
    status.private_directory(data)
    parent = data / BACKUP
    if original is not None and not os.path.lexists(parent):
        parent.mkdir(mode=0o700)
        palette.fsync_dir(data)
    status.private_directory(parent, private=True)
    file = parent / ORIGINAL
    if original is not None and not os.path.lexists(file):
        if volume.digest(original) != BASE:
            raise ValueError("Unrecognized corrected status baseline")
        _new_private(file, original)
    expected = palette.expected(file, BASE)
    verified = _private(file, len(expected))
    if volume.digest(verified) != BASE:
        raise ValueError("Exact status rollback bytes changed")
    return verified


def _pair(data: Path, mac: str, enrollment: bytes | None) -> bool:
    if not os.path.lexists(data / PAIR):
        return False
    pairing = c3_palette_lms._Pairing.load(data)
    if pairing.target.hex(":") != mac:
        raise ValueError("Existing palette pair selects another player")
    if enrollment is not None:
        current = _private(data / PAIR, c3_palette_lms.PAIR_LENGTH)
        if not hmac.compare_digest(_fingerprint(current), enrollment):
            raise ValueError("Foreign palette pair replaced installer-owned enrollment")
    return True


def _fingerprint(record: bytes) -> bytes:
    return volume.digest(record).encode() + b"\n"


def _validated_pair(record: bytes, mac: str) -> None:
    match = c3_palette_lms.PAIR.fullmatch(record)
    if (
        match is None
        or match[1] != mac.replace(":", "").encode()
        or match[2] == b"0" * 64
    ):
        raise ValueError("Invalid private enrollment record for the pinned C3")


def disk(root: Path, data: Path, mac: str) -> Disk:
    status.private_directory(data)
    for path in status.FILES:
        if path != PROVIDER:
            digest = palette.CANDIDATE.get(
                path, status.palette_stage.DEPLOYED_C3_BASELINE.get(path)
            )
            assert digest is not None
            palette.expected(root / path, digest)
    palette.expected(root / status.stage.HELPER, status.STAGE[status.stage.HELPER])
    palette.backup_at(data, None)
    status.backup_at(data, None)
    if status.lms.selected(data) != mac:
        raise ValueError("Corrected C3 status selector is not the selected player")
    source = volume.read_regular(root / PROVIDER)
    status.assert_target(source, mac)
    digest = volume.digest(source)
    if digest not in (BASE, STAGE[PROVIDER]):
        raise ValueError("Unrecognized corrected status/palette-push provider")
    helper = (
        palette.expected(root / HELPER, STAGE[HELPER])
        if os.path.lexists(root / HELPER)
        else None
    )
    parent = data / BACKUP
    enrollment = None
    if os.path.lexists(parent):
        status.private_directory(parent, private=True)
        if any(p.name not in (ORIGINAL, ENROLLMENT) for p in parent.iterdir()):
            raise ValueError("Unexpected palette push backup contents")
        if os.path.lexists(parent / ENROLLMENT):
            enrollment = _private(parent / ENROLLMENT, 65)
            if re.fullmatch(rb"[0-9a-f]{64}\n", enrollment) is None:
                raise ValueError("Invalid palette enrollment receipt")
    if digest == BASE and helper is None and enrollment is None:
        kind = "events"
        if os.path.lexists(parent / ORIGINAL):
            backup(data)
    else:
        backup(data)
        kind = "push" if digest == STAGE[PROVIDER] and helper is not None else "partial"
    paired = _pair(data, mac, enrollment)
    if enrollment is not None and not paired and kind == "push":
        kind = "partial"  # Enrollment was withdrawn; use rollback before retry.
    return Disk(kind, source, helper, enrollment, paired)


def validate_bundle(bundle: dict[Path, bytes]) -> None:
    if bundle.keys() != STAGE.keys():
        raise ValueError("Expected the two exact staged palette-push files")
    for path, digest in STAGE.items():
        blob = bundle[path]
        if volume.digest(blob) != digest:
            raise ValueError(f"Unverified palette push stage: {path.name}")
        compile(blob, str(path), "exec")


def _new_private(path: Path, content: bytes) -> None:
    palette.write_file(path, None, content, 0o600, os.geteuid(), os.getegid())


def _revoke(data: Path, mac: str, enrollment: bytes) -> None:
    pair = data / PAIR
    if _pair(data, mac, enrollment):
        before = pair.lstat()
        if not hmac.compare_digest(
            _fingerprint(_private(pair, c3_palette_lms.PAIR_LENGTH)), enrollment
        ):
            raise ValueError("Palette enrollment changed before compare-revoke")
        after = pair.lstat()
        if (before.st_dev, before.st_ino, before.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_ctime_ns,
        ):
            raise ValueError("Palette enrollment inode changed before compare-revoke")
        pair.unlink()
        palette.fsync_dir(data)
    marker = data / BACKUP / ENROLLMENT
    if not hmac.compare_digest(_private(marker, 65), enrollment):
        raise ValueError("Palette push enrollment receipt changed")
    marker.unlink()
    palette.fsync_dir(marker.parent)


def restore(root: Path, data: Path, mac: str, seen: Disk) -> bool:
    original = backup(data)
    reload = seen.provider != original
    if seen.enrollment is not None:
        _revoke(data, mac, seen.enrollment)
    if reload:
        palette.write_provider(root, seen.provider, original)
    if seen.helper is not None:
        palette.remove_helpers(root, {HELPER: seen.helper})
    if disk(root, data, mac).kind != "events":
        raise ValueError("Exact status predecessor not restored")
    return reload


def _result(seen: Disk, changed: bool, reload: bool) -> int:
    print(
        f"C3 palette push disk: {seen.kind}; changed={int(changed)}; "
        f"reload={int(reload)}; paired={int(seen.paired)}"
    )
    return 2 if seen.kind == "partial" else 0


def action_at(
    op: str,
    root: Path,
    data: Path,
    mac: str,
    bundle: dict[Path, bytes] | None,
    quiet: Callable[[], None],
    record: bytes | None = None,
) -> int:
    if op not in OPERATIONS or (
        op != "apply" and (bundle is not None or record is not None)
    ):
        raise ValueError("Invalid palette push operation")
    if op == "apply":
        validate_bundle(bundle or {})
        if record is not None:
            _validated_pair(record, mac)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(
            fd, (fcntl.LOCK_SH if op == "check" else fcntl.LOCK_EX) | fcntl.LOCK_NB
        )
        seen = disk(root, data, mac)
        if op == "check" or (op, seen.kind) == ("rollback", "events"):
            return _result(seen, False, False)
        if op == "revoke-enrollment":
            # Revocation only: preserve the running provider/renderers. A
            # partial classification is acceptable solely for its missing key.
            if seen.helper is None or volume.digest(seen.provider) != STAGE[PROVIDER]:
                raise ValueError(
                    "No exact palette push stack for enrollment-only revoke"
                )
            if seen.enrollment is None:
                return _result(seen, False, False)
            _revoke(data, mac, seen.enrollment)
            dormant = disk(root, data, mac)
            if dormant.paired or dormant.kind != "push":
                raise ValueError("Enrollment withdrawal not verified")
            return _result(dormant, True, False)
        if op == "apply" and seen.kind == "push":
            if record is not None:
                raise ValueError("No-op apply cannot enroll or overwrite a live pair")
            return _result(seen, False, False)
        quiet()
        if op == "rollback":
            reload = restore(root, data, mac, seen)
            return _result(disk(root, data, mac), True, reload)
        if seen.kind != "events" or bundle is None:
            raise ValueError("Known partial state: use exact rollback")
        if record is not None and seen.paired:
            raise ValueError(
                "Existing palette pair is already authorized; never overwrite"
            )
        backup(data, seen.provider)
        prior = (root / PROVIDER).lstat()
        try:
            if record is not None:
                _new_private(data / BACKUP / ENROLLMENT, _fingerprint(record))
                _new_private(data / PAIR, record)
            palette.write_file(
                root / HELPER,
                None,
                bundle[HELPER],
                stat.S_IMODE(prior.st_mode),
                prior.st_uid,
                prior.st_gid,
            )
            palette.write_provider(root, seen.provider, bundle[PROVIDER])
            verified = disk(root, data, mac)
            if verified.kind != "push":
                raise ValueError("Palette push stage not verified")
        except (OSError, ValueError):
            try:
                restore(root, data, mac, disk(root, data, mac))
            except (OSError, ValueError) as err:
                raise ValueError(
                    "Interrupted stage: exact rollback unverified; no restart"
                ) from err
            raise
        return _result(verified, True, True)
    finally:
        os.close(fd)


def remote_main(
    op: str, mac: str, peer: str, staged: dict[str, bytes] | None, record: bytes | None
) -> int:
    try:
        status.canonical(mac, peer)
        root = volume.installed_package_root()
        data = Path("/data")
        if op.startswith(("idle-", "ready-")):
            phase, want, expected_pair = op.split("-")
            state = disk(root, data, mac)
            if (
                want not in ("events", "push")
                or expected_pair not in ("0", "1")
                or state.kind != want
                or int(state.paired) != int(expected_pair)
            ):
                raise ValueError("Requested verified disk state changed")
            if phase == "ready":
                loader = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with loader.open("http://127.0.0.1:8095/", timeout=3) as reply:
                    if reply.status != 200:
                        raise ValueError("Music Assistant HTTP not ready")
            status.native_peers(mac, peer, idle=phase == "idle")
            if phase == "idle":
                status.spotify_idle(mac)
            return 0
        if op != "revoke-enrollment":
            status.native_peers(mac, peer, idle=False)

        def quiet():
            status.native_peers(mac, peer, idle=True)
            status.spotify_idle(mac)

        return action_at(
            op,
            root,
            data,
            mac,
            {Path(key): blob for key, blob in staged.items()} if staged else None,
            quiet,
            record,
        )
    except (
        OSError,
        ValueError,
        SyntaxError,
        subprocess.SubprocessError,
        PackageNotFoundError,
    ) as err:
        _report(err)
        return 2


def _report(err: BaseException) -> None:
    # Never include subprocess output, arguments, or a parsed pair in failures.
    print(
        f"C3 palette push: {err if isinstance(err, ValueError) else type(err).__name__}",
        file=sys.stderr,
    )


def program(bundle: dict[Path, bytes] | None, record: bytes | None) -> bytes:
    base, tail = status.program(None).rsplit(b"\nsys.exit(", 1)
    if tail != b"module.remote_main(*sys.argv[1:], None))\n":
        raise ValueError("Unrecognized guarded worker wrapper")
    here = Path(__file__).parent
    worker = bytearray(base + b"\n")
    for name in ("c3_palette_lms", "c3_palette_push_stage", "c3_palette_push_install"):
        source = (here / (name + ".py")).read_bytes()
        worker.extend(
            f"module = types.ModuleType({name!r})\n"
            f"sys.modules[module.__name__] = module\n"
            f"exec(compile({source!r}, {(name + '.py')!r}, 'exec'), module.__dict__)\n".encode()
        )
    staged = {p.as_posix(): data for p, data in bundle.items()} if bundle else None
    # SSH passes this program on stdin only. There is no key in argv, env, or a
    # transient local file, and no logging of the program or remote stdout bytes.
    worker.extend(
        f"sys.exit(module.remote_main(*sys.argv[1:], {staged!r}, {record!r}))\n".encode()
    )
    return bytes(worker)


def c3_gate(
    host: str,
    peer: str,
    *,
    idle: bool,
    allow_waiting: bool,
    paired: tuple[str, str] | None,
) -> None:
    result = ssh.ssh(
        host,
        [
            "sh",
            "-c",
            status.C3_PROBE,
            "c3-palette-push",
            peer,
            "idle" if idle else "check",
        ],
    )
    tokens = result.stdout.decode("ascii").split()
    if (
        result.returncode
        or len(tokens) != 4
        or (tokens[0], tokens[1])
        not in {(status.EVENT_RUST, status.EVENT_INIT), paired}
        or tokens[2] != "1"
        or tokens[3] not in (("events", "waiting") if allow_waiting else ("events",))
    ):
        raise ValueError("C3 peer/PCM or exact active event-status daemon unverified")


def paired_elf(path: Path, digest: str, init: str) -> tuple[str, str]:
    if (digest, init) != C3_PUSH_PAIR:
        raise ValueError(
            "Exact independently verified C3 candidate ELF/init hashes required"
        )
    blob = palette.expected(path, digest)
    if (
        len(blob) < 52
        or blob[:6] != b"\x7fELF\x01\x01"
        or blob[18:20] != b"\x08\x00"
        or any(marker not in blob for marker in (b"c3pal2", b"c3pstate2", b"c3listen1"))
    ):
        raise ValueError(
            "Expected a tested MIPS C3 v2 event candidate, not the current v1 ELF"
        )
    return digest, init


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    actions = p.add_mutually_exclusive_group(required=True)
    for op in OPERATIONS:
        actions.add_argument("--" + op, dest="action", action="store_const", const=op)
    p.add_argument("--host", default="ha")
    p.add_argument("--c3-host", default="audiopro")
    p.add_argument("--container", default="app_d5369777_music_assistant")
    p.add_argument("--expect-container-id", required=True)
    p.add_argument("--player-mac", required=True)
    p.add_argument("--expect-c3-peer", required=True)
    p.add_argument("--stage", type=Path)
    p.add_argument("--paired-rust", type=Path)
    p.add_argument("--pinned-client-sha256")
    p.add_argument("--pinned-init-sha256")
    p.add_argument("--pair-stdin", action="store_true")
    p.add_argument("--owner-opt-in", action="store_true")
    p.add_argument("--quiet-window-confirmed", action="store_true")
    p.add_argument("--restart", action="store_true")
    args = p.parse_args()
    try:
        mac, peer = status.canonical(args.player_mac, args.expect_c3_peer)
        for label in (args.host, args.c3_host, args.container):
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", label):
                raise ValueError("Invalid host, peer alias, or container label")
        if not palette.ID_PATTERN.fullmatch(args.expect_container_id):
            raise ValueError("The exact full approved MA container ID is required")
        if args.action in ("apply", "rollback") and not args.quiet_window_confirmed:
            raise ValueError(
                "Owner-confirmed quiet window for all MA audio is required"
            )
        if args.action in ("check", "revoke-enrollment") and args.restart:
            raise ValueError("Check and enrollment-only revocation cannot restart")
        if args.action != "apply" and (
            args.stage is not None
            or args.paired_rust is not None
            or args.pair_stdin
            or args.owner_opt_in
        ):
            raise ValueError("Stage, enrollment, ELF, and owner opt-in are apply-only")
        pins = args.pinned_client_sha256, args.pinned_init_sha256
        paired = C3_PUSH_PAIR
        if any(pins) and pins != paired:
            raise ValueError(
                "Explicit candidate ELF/init hashes do not match tested pair"
            )
        bundle, record = None, None
        if args.action == "apply":
            if not args.owner_opt_in or args.stage is None or args.paired_rust is None:
                raise ValueError(
                    "Explicit opt-in, exact MA stage and verified paired C3 candidate required"
                )
            paired = paired_elf(args.paired_rust, *paired)
            bundle = {path: volume.read_regular(args.stage / path) for path in STAGE}
            validate_bundle(bundle)
            if args.pair_stdin:
                if sys.stdin.isatty():
                    raise ValueError(
                        "Use a private program pipe for enrollment, not terminal input"
                    )
                record = sys.stdin.buffer.read(c3_palette_lms.PAIR_LENGTH + 1)
                _validated_pair(record, mac)
        before = status.container_generation(
            args.host, args.container, args.expect_container_id
        )

        def c3(*, idle: bool) -> None:
            c3_gate(args.c3_host, peer, idle=idle, allow_waiting=False, paired=paired)

        def remote(op, payload=None, key=None):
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
                program(payload, key),
            )

        if args.action != "revoke-enrollment":
            c3(idle=args.action != "check")
        if status.container_generation(args.host, args.container, before[0]) != before:
            raise status.GenerationChanged(
                "MA changed while checking the live C3 event-status peer"
            )
        result = remote(args.action, bundle, record)
        # installed_package_root verifies these versions and writes its exact
        # version line before action_at prints the disk receipt.
        match = RECEIPT.fullmatch(result.stdout)
        if match is not None:
            print(result.stdout.decode("ascii"), end="")
        if result.returncode:
            if re.fullmatch(rb"C3 palette push: [^\r\n]{1,250}\n", result.stderr):
                print(
                    result.stderr.decode("ascii", errors="replace"),
                    end="",
                    file=sys.stderr,
                )
            return result.returncode
        if match is None:
            raise ValueError("Exact stage receipt unrecognized; no restart")
        want = b"push" if args.action == "apply" else b"events"
        if args.action == "check":
            if match.group(2, 3) != (b"0", b"0"):
                raise ValueError("Read-only disk receipt claimed a mutation")
            return 0
        if args.action == "revoke-enrollment":
            if match[1] != b"push" or match[3] != b"0":
                raise ValueError("Enrollment-only withdrawal receipt unverified")
            return 0
        if match[1] != want or (match[2], match[3]) == (b"0", b"1"):
            raise ValueError("Requested verified disk state not confirmed; no restart")
        if not args.restart or match[3] != b"1":
            return 0

        c3(idle=True)
        scope = want.decode() + "-" + match[4].decode()
        if remote("idle-" + scope).returncode:
            raise ValueError(
                "Quiet/pinned MA check no longer passes; disk staged, no restart"
            )

        def ready() -> bool:
            if remote("ready-" + scope).returncode:
                return False
            c3(idle=False)
            return True

        if not status.wait_restart(args.host, args.container, before, ready):
            print(
                "MA restart/readiness not proven. Inspect same-ID disk and runtime; no retry.",
                file=sys.stderr,
            )
            return 3
        print(
            "One same-ID MA restart, HTTP, exact disk and C3 event-status ready; visual chain not exercised."
        )
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        _report(err)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
