"""One guarded MA restart for the exact C3 MD3 opt-in and optional pairing."""

from __future__ import annotations

import argparse
import fcntl
import hmac
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import TYPE_CHECKING

import c3_material_vibrant as vibrant
import c3_md3_vendor as vendor
import c3_palette_md3_stage as stage
import c3_palette_push_install as base

if TYPE_CHECKING:
    from collections.abc import Callable

PROVIDER = stage.PROVIDER
BASE = base.STAGE[PROVIDER]
STAGE = {
    PROVIDER: "e05ec55e2bc981f9fefeb3b77db3d5f9b982b0fb30d75f21950829a84886dc7b",
    stage.MD3: "4b4491153d303a111cbd941b6b6e0ce8e66783314b4338bd8ee1162d72908e82",
    stage.EXTRACTOR: "4c2438223520db9309c5b9fef24bf2ed444a9f0b4faa6b7d8352c66f247ba692",
    stage.VENDOR: "a7c5f52b647299c0cf172f20fcf2a163d73c3a6ac8e81b7c72382812432454c8",
}
SELECTOR, SELECT_VALUE = ".c3-palette-md3", b"md3-vibrant-2025\n"
BACKUP, ORIGINAL, ENROLL = (
    "c3-md3-rollback-v1",
    "provider-with-push.py",
    "owned-pair.sha256",
)
OPS = ("check", "apply", "rollback", "revoke-enrollment")
RECEIPT = re.compile(
    re.escape(base.VERSION_LINE)
    + rb"C3 MD3 disk: (push|md3|partial); changed=([01]); reload=([01]); paired=([01])\n"
    + rb"C3 MD3 process generation: ([0-9]{1,20})\n"
)


@dataclass(frozen=True, slots=True, repr=False)
class Disk:
    kind: str
    provider: bytes
    helpers: dict[Path, bytes]
    opted: bool
    vendored: bool
    enrollment: bytes | None
    paired: bool


def _lex(path: Path) -> bool:
    return os.path.lexists(path)


def _receipt(path: Path) -> bytes | None:
    if not _lex(path):
        return None
    marker = base._private(path, 65)
    if re.fullmatch(rb"[0-9a-f]{64}\n", marker) is None:
        raise ValueError("Invalid owned MD3 enrollment receipt")
    return marker


def _backup(data: Path, original: bytes | None = None) -> bytes:
    parent = data / BACKUP
    if original is not None and not _lex(parent):
        parent.mkdir(mode=0o700)
        base.palette.fsync_dir(data)
    base.status.private_directory(parent, private=True)
    file = parent / ORIGINAL
    if original is not None and not _lex(file):
        if base.volume.digest(original) != BASE:
            raise ValueError("Refusing to back up unverified palette-v2 provider")
        base._new_private(file, original)
    content = base.palette.expected(file, BASE)
    actual = base._private(file, len(content))
    if actual != content:
        raise ValueError("MD3 rollback provider changed")
    return actual


def disk(root: Path, data: Path, mac: str) -> Disk:
    base.status.private_directory(data)
    # Exact palette-v2 stack under MD3, including the native cache implementation.
    for path, digest in stage.REQUIRED.items():
        if path != PROVIDER:
            base.palette.expected(root / path, digest)
    for path in base.status.FILES:
        if path != PROVIDER:
            digest = base.palette.CANDIDATE.get(
                path, base.status.palette_stage.DEPLOYED_C3_BASELINE.get(path)
            )
            assert digest is not None
            base.palette.expected(root / path, digest)
    base.palette.backup_at(data, None)
    base.status.backup_at(data, None)
    base.backup(data)
    if base.status.lms.selected(data) != mac:
        raise ValueError("MD3 needs the exact existing C3 event selector")
    previous = _receipt(data / base.BACKUP / base.ENROLLMENT)
    source = base.volume.read_regular(root / PROVIDER)
    base.status.assert_target(source, mac)
    digest = base.volume.digest(source)
    if digest not in (BASE, STAGE[PROVIDER]):
        raise ValueError("Unverified v2/MD3 provider bytes")
    helpers = {
        path: base.palette.expected(root / path, expected)
        for path, expected in STAGE.items()
        if path != PROVIDER and _lex(root / path)
    }
    opted = _lex(data / SELECTOR)
    if opted and base._private(data / SELECTOR, len(SELECT_VALUE)) != SELECT_VALUE:
        raise ValueError("Unexpected MD3 opt-in file; not replaced")
    vendored = _lex(data / vendor.DIR)
    if vendored:
        vendor.verify(data / vendor.DIR)
    folder = data / BACKUP
    enrollment = None
    if _lex(folder):
        base.status.private_directory(folder, private=True)
        if any(p.name not in (ORIGINAL, ENROLL) for p in folder.iterdir()):
            raise ValueError("Unexpected MD3 backup contents")
        enrollment = _receipt(folder / ENROLL)
    if previous is not None and enrollment is not None:
        raise ValueError("Two owned MD3 pairing receipts; refusing ambiguity")
    paired = base._pair(data, mac, enrollment or previous)
    if (
        digest == BASE
        and not helpers
        and not opted
        and not vendored
        and enrollment is None
    ):
        kind = "push"
        if _lex(folder / ORIGINAL):
            _backup(data)
    else:
        _backup(data)
        kind = (
            "md3"
            if digest == STAGE[PROVIDER]
            and len(helpers) == len(STAGE) - 1
            and opted
            and vendored
            and (enrollment is None or paired)
            else "partial"
        )
    return Disk(kind, source, helpers, opted, vendored, enrollment, paired)


def _validated(bundle: dict[Path, bytes]) -> None:
    if bundle.keys() != STAGE.keys():
        raise ValueError("Expected the four exact staged MD3 files")
    for path, expected in STAGE.items():
        content = bundle[path]
        if base.volume.digest(content) != expected:
            raise ValueError(f"MD3 stage digest mismatch: {path.name}")
        compile(content, str(path), "exec")


def _runtime() -> bool:
    return vendor.prove_vibrant(vibrant)


def _withdraw(data: Path, mac: str, receipt: bytes) -> None:
    pair, record = data / base.PAIR, data / BACKUP / ENROLL
    if base._pair(data, mac, receipt):
        before = pair.lstat()
        if not hmac.compare_digest(
            base._fingerprint(base._private(pair, base.c3_palette_lms.PAIR_LENGTH)),
            receipt,
        ):
            raise ValueError("Foreign MD3 pair; not removed")
        after = pair.lstat()
        if (before.st_dev, before.st_ino, before.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_ctime_ns,
        ):
            raise ValueError("MD3 pair changed; not removed")
        pair.unlink()
        base.palette.fsync_dir(data)
    if not hmac.compare_digest(base._private(record, 65), receipt):
        raise ValueError("MD3 enrollment receipt changed")
    record.unlink()
    base.palette.fsync_dir(record.parent)


def restore(root: Path, data: Path, mac: str, seen: Disk) -> bool:
    original = _backup(data)
    reload = seen.provider != original
    if seen.enrollment is not None:
        _withdraw(data, mac, seen.enrollment)
    if reload:
        base.palette.write_provider(root, seen.provider, original)
    if seen.opted:
        marker = data / SELECTOR
        if base._private(marker, len(SELECT_VALUE)) != SELECT_VALUE:
            raise ValueError("MD3 opt-in changed during rollback")
        marker.unlink()
        base.palette.fsync_dir(data)
    if seen.helpers:
        base.palette.remove_helpers(root, seen.helpers)
    if seen.vendored:
        private = data / vendor.DIR
        vendor.verify(private)
        shutil.rmtree(private)
        base.palette.fsync_dir(data)
    if disk(root, data, mac).kind != "push":
        raise ValueError("Exact palette-v2 predecessor not restored")
    return reload


def _result(seen: Disk, changed: bool, reload: bool) -> int:
    print(
        f"C3 MD3 disk: {seen.kind}; changed={int(changed)}; "
        f"reload={int(reload)}; paired={int(seen.paired)}"
    )
    return 2 if seen.kind == "partial" else 0


def _process_generation() -> int:
    return base.status._proc_start(Path("/proc/1"))


def cancel_disk(root: Path, data: Path, mac: str, expected_pid1: int) -> int:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if _process_generation() != expected_pid1:
            raise ValueError("MA process changed before unactivated disk cancellation")
        seen = disk(root, data, mac)
        if seen.kind != "md3" or not restore(root, data, mac, seen):
            raise ValueError("Unactivated MD3 stage not recognized; not touched")
        if _process_generation() != expected_pid1:
            raise ValueError("MA process changed during disk cancellation")
        _result(disk(root, data, mac), True, False)
        print(f"C3 MD3 process generation: {expected_pid1}")
        return 0
    finally:
        os.close(fd)


def action_at(
    op: str,
    root: Path,
    data: Path,
    mac: str,
    quiet: Callable[[], None],
    bundle: dict[Path, bytes] | None = None,
    wheel: bytes | None = None,
    apache: bytes | None = None,
    record: bytes | None = None,
) -> int:
    if op not in OPS or (
        op != "apply" and any(v is not None for v in (bundle, wheel, apache, record))
    ):
        raise ValueError("Invalid MD3 operation/configuration")
    if op == "apply":
        _validated(bundle or {})
        vendor.unpack(wheel or b"", apache or b"")
        if record is not None:
            base._validated_pair(record, mac)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(
            fd, (fcntl.LOCK_SH if op == "check" else fcntl.LOCK_EX) | fcntl.LOCK_NB
        )
        seen = disk(root, data, mac)
        if op == "check" or (op, seen.kind) == ("rollback", "push"):
            return _result(seen, False, False)
        if op == "revoke-enrollment":
            if base.volume.digest(seen.provider) != STAGE[PROVIDER] or not (
                seen.opted and seen.vendored and len(seen.helpers) == len(STAGE) - 1
            ):
                raise ValueError(
                    "Exact installed MD3 stack required for enrollment-only revoke"
                )
            if seen.enrollment is None:
                return _result(seen, False, False)
            _withdraw(data, mac, seen.enrollment)
            return _result(disk(root, data, mac), True, False)
        if op == "apply" and seen.kind == "md3":
            if record is not None:
                raise ValueError("No-op MD3 apply cannot enroll or overwrite a key")
            return _result(seen, False, False)
        quiet()
        if op == "rollback":
            reload = restore(root, data, mac, seen)
            return _result(disk(root, data, mac), True, reload)
        if seen.kind != "push" or bundle is None or wheel is None or apache is None:
            raise ValueError("Known partial state: use exact rollback")
        if record is not None and seen.paired:
            raise ValueError(
                "Existing palette pair is already authorized; never overwrite"
            )
        _backup(data, seen.provider)
        prior = (root / PROVIDER).lstat()
        try:
            vendored = data / vendor.DIR
            vendor.install(vendored, wheel, apache)
            if not vendor.activate(vendored, _runtime):
                raise ValueError(
                    "Exact Material Vibrant runtime self-test failed; no restart"
                )
            if record is not None:
                base._new_private(data / BACKUP / ENROLL, base._fingerprint(record))
                base._new_private(data / base.PAIR, record)
            for path, blob in bundle.items():
                if path != PROVIDER:
                    base.palette.write_file(
                        root / path,
                        None,
                        blob,
                        stat.S_IMODE(prior.st_mode),
                        prior.st_uid,
                        prior.st_gid,
                    )
            base._new_private(data / SELECTOR, SELECT_VALUE)
            base.palette.write_provider(root, seen.provider, bundle[PROVIDER])
            verified = disk(root, data, mac)
            if verified.kind != "md3":
                raise ValueError("Exact MD3 disk stage unverified")
        except Exception:
            # Partial results can be restored only if every touched file is still
            # recognized. Audio provider reload is never attempted here.
            try:
                restore(root, data, mac, disk(root, data, mac))
            except (OSError, ValueError) as err:
                raise ValueError(
                    "Interrupted MD3 stage; rollback unverified, no restart"
                ) from err
            raise
        return _result(verified, True, True)
    finally:
        os.close(fd)


def remote_main(
    op: str,
    mac: str,
    peer: str,
    staged: dict[str, bytes] | None,
    wheel: bytes | None,
    apache: bytes | None,
    record: bytes | None,
) -> int:
    try:
        base.status.canonical(mac, peer)
        root, data = base.volume.installed_package_root(), Path("/data")
        if m := re.fullmatch(r"cancel-([0-9]{1,20})", op):
            if any(obj is not None for obj in (staged, wheel, apache, record)):
                raise ValueError("Unexpected payload on disk-only MD3 cancellation")
            return cancel_disk(root, data, mac, int(m[1]))
        if op.startswith(("idle-", "ready-")):
            phase, want, expected_pair = op.split("-")
            observed = disk(root, data, mac)
            if (
                want not in ("push", "md3")
                or expected_pair not in ("0", "1")
                or observed.kind != want
                or int(observed.paired) != int(expected_pair)
            ):
                raise ValueError("Requested verified MD3 disk state changed")
            if phase == "ready":
                loader = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with loader.open("http://127.0.0.1:8095/", timeout=3) as reply:
                    if reply.status != 200:
                        raise ValueError("Music Assistant HTTP not ready")
            base.status.native_peers(mac, peer, idle=phase == "idle")
            if phase == "idle":
                base.status.spotify_idle(mac)
            return 0
        if op != "revoke-enrollment":
            base.status.native_peers(mac, peer, idle=False)

        def quiet():
            base.status.native_peers(mac, peer, idle=True)
            base.status.spotify_idle(mac)

        result = action_at(
            op,
            root,
            data,
            mac,
            quiet,
            {Path(key): content for key, content in staged.items()} if staged else None,
            wheel,
            apache,
            record,
        )
        print(f"C3 MD3 process generation: {_process_generation()}")
        return result
    except (
        OSError,
        ValueError,
        RuntimeError,
        ImportError,
        SyntaxError,
        subprocess.SubprocessError,
        PackageNotFoundError,
    ) as err:
        base._report(err)
        return 2


def program(
    bundle: dict[Path, bytes] | None,
    wheel: bytes | None = None,
    apache: bytes | None = None,
    record: bytes | None = None,
) -> bytes:
    previous, tail = base.program(None, None).rsplit(b"\nsys.exit(", 1)
    if tail != b"module.remote_main(*sys.argv[1:], None, None))\n":
        raise ValueError("Unrecognized approved palette-v2 worker wrapper")
    worker = bytearray(previous + b"\n")
    here = Path(__file__).parent
    for name in (
        "c3_material_vibrant",
        "c3_md3_vendor",
        "c3_palette_md3_stage",
        "c3_palette_md3_install",
    ):
        source = (here / (name + ".py")).read_bytes()
        worker.extend(
            f"module = types.ModuleType({name!r})\n"
            f"sys.modules[module.__name__] = module\n"
            f"exec(compile({source!r}, {(name + '.py')!r}, 'exec'), module.__dict__)\n".encode()
        )
    staged = {p.as_posix(): data for p, data in bundle.items()} if bundle else None
    worker.extend(
        f"sys.exit(module.remote_main(*sys.argv[1:], {staged!r}, {wheel!r}, {apache!r}, {record!r}))\n".encode()
    )
    return bytes(worker)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    choices = p.add_mutually_exclusive_group(required=True)
    for op in OPS:
        choices.add_argument("--" + op, dest="action", action="store_const", const=op)
    p.add_argument("--host", default="ha")
    p.add_argument("--c3-host", default="audiopro")
    p.add_argument("--container", default="app_d5369777_music_assistant")
    p.add_argument("--expect-container-id", required=True)
    p.add_argument("--player-mac", required=True)
    p.add_argument("--expect-c3-peer", required=True)
    p.add_argument("--stage", type=Path)
    p.add_argument("--wheel", type=Path)
    p.add_argument("--google-license", type=Path)
    p.add_argument("--paired-rust", type=Path)
    p.add_argument("--pair-stdin", action="store_true")
    p.add_argument("--owner-opt-in", action="store_true")
    p.add_argument("--quiet-window-confirmed", action="store_true")
    p.add_argument("--restart", action="store_true")
    args = p.parse_args()
    action = args.action
    try:
        mac, peer = base.status.canonical(args.player_mac, args.expect_c3_peer)
        for label in (args.host, args.c3_host, args.container):
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", label):
                raise ValueError("Invalid host/C3 alias or container")
        if not base.palette.ID_PATTERN.fullmatch(args.expect_container_id):
            raise ValueError("Exact full approved MA container ID required")
        if action in ("apply", "rollback") and not args.quiet_window_confirmed:
            raise ValueError("Owner-confirmed quiet window for all MA audio required")
        if action in ("check", "revoke-enrollment") and args.restart:
            raise ValueError("Check and enrollment-only revocation cannot restart")
        install_args = (args.stage, args.wheel, args.google_license, args.paired_rust)
        if action != "apply" and (
            any(install_args) or args.owner_opt_in or args.pair_stdin
        ):
            raise ValueError("Stage, enrollment and owner opt-in are apply-only")
        bundle = wheel = apache = record = None
        if action == "apply":
            if not all(install_args) or not args.owner_opt_in:
                raise ValueError(
                    "Exact staged modules, vendor wheel/licenses, opt-in and C3 ELF required"
                )
            base.paired_elf(args.paired_rust, *base.C3_PUSH_PAIR)
            bundle = {
                path: base.volume.read_regular(args.stage / path) for path in STAGE
            }
            _validated(bundle)
            wheel = base.palette.expected(args.wheel, vendor.WHEEL_SHA)
            apache = base.palette.expected(args.google_license, vendor.APACHE_SHA)
            vendor.unpack(wheel, apache)
            if args.pair_stdin:
                if sys.stdin.isatty():
                    raise ValueError(
                        "Use a private named program pipe, not terminal input"
                    )
                record = sys.stdin.buffer.read(base.c3_palette_lms.PAIR_LENGTH + 1)
                base._validated_pair(record, mac)
        before = base.status.container_generation(
            args.host, args.container, args.expect_container_id
        )

        def c3(*, idle: bool) -> None:
            base.c3_gate(
                args.c3_host,
                peer,
                idle=idle,
                allow_waiting=False,
                paired=base.C3_PUSH_PAIR,
            )

        def remote(op, payload=None, binary=None, license=None, key=None):
            return base.ssh.ssh(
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
                program(payload, binary, license, key),
            )

        if action != "revoke-enrollment":
            c3(idle=action != "check")
        if (
            base.status.container_generation(args.host, args.container, before[0])
            != before
        ):
            raise base.status.GenerationChanged("MA changed during MD3 preflight")
        result = remote(action, bundle, wheel, apache, record)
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
            raise ValueError("Exact MD3 disk receipt unrecognized; no restart")
        observed, changed, reload, paired, process = match.groups()
        if action == "check":
            if (changed, reload) != (b"0", b"0"):
                raise ValueError("Read-only MD3 receipt claimed a mutation")
            return 0
        if action == "revoke-enrollment":
            if observed != b"md3" or reload != b"0":
                raise ValueError("Enrollment-only MD3 receipt unverified")
            return 0
        wanted = b"md3" if action == "apply" else b"push"
        if observed != wanted or (changed, reload) == (b"0", b"1"):
            raise ValueError("Requested verified MD3 state not confirmed; no restart")
        if not args.restart or reload != b"1":
            return 0

        scope = wanted.decode() + "-" + paired.decode()
        try:
            c3(idle=True)
            if remote("idle-" + scope).returncode:
                raise ValueError("MA not quiet/verified after staging")
        except (OSError, ValueError, subprocess.SubprocessError) as err:
            if action != "apply" or changed != b"1":
                raise ValueError("Quiet check failed; no restart") from err
            if (
                base.status.container_generation(args.host, args.container, before[0])
                != before
            ):
                raise ValueError(
                    "MA changed after staging; inspect disk/runtime, no retry"
                ) from err
            cancelled = remote("cancel-" + process.decode())
            reply = RECEIPT.fullmatch(cancelled.stdout)
            if (
                cancelled.returncode
                or reply is None
                or reply.group(1, 2, 3, 5) != (b"push", b"1", b"0", process)
                or base.status.container_generation(
                    args.host, args.container, before[0]
                )
                != before
            ):
                raise ValueError(
                    "Quiet check failed and original disk restore unconfirmed; no restart"
                ) from err
            raise ValueError(
                "Quiet check failed; exact original v2 disk restored without restart"
            ) from err

        def ready() -> bool:
            if remote("ready-" + scope).returncode:
                return False
            c3(idle=False)
            return True

        if not base.status.wait_restart(args.host, args.container, before, ready):
            print(
                "MA restart/readiness not proven. Inspect same-ID disk/runtime; no retry.",
                file=sys.stderr,
            )
            return 3
        print(
            "One same-ID MA restart, HTTP, exact stage and native C3 status verified; optics not tested."
        )
        return 0
    except (
        OSError,
        ValueError,
        RuntimeError,
        ImportError,
        subprocess.SubprocessError,
    ) as err:
        base._report(err)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
