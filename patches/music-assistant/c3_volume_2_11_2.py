"""Check, apply or restore the C3 patch on exact MA 2.11.2 and 2.11.3 sources."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import sys
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, distribution, distributions
from pathlib import Path
from tempfile import NamedTemporaryFile

EXAMPLE_ID = "02:00:00:00:00:57"
PATCH = Path(__file__).with_suffix(".patch")
BACKUP_SUFFIX = ".c3-volume-2112-stock"
PULSE_CAPTURE = Path("music_assistant/helpers/pulse_capture.py")
SPOTIFY_PROVIDER = Path("music_assistant/providers/spotify_connect/provider.py")
SOLOIST_BACKEND = Path("music_assistant/providers/spotify_connect/soloist/backend.py")
PREVIOUS_PROVIDERS = {
    "33f3a017d209ba0e27028d7be60b3212e3d98ebfbdf0e61c527129fd79f7acc6",
    "0e21b178ab6af58f0f20436a145ba8c469416db6dab4a69bf0f18599074220d6",
    "be12ecd6fdb64a96944c785160c17b1f2b4fb353155e51418cb5cebe90d96176",
}
STOCK = {
    Path(
        "music_assistant/providers/squeezelite/provider.py"
    ): "ec77e316c89720a4039fea885c9a9a9eb2ce95db45c3056b50be8b4107fc5720",
    SPOTIFY_PROVIDER: "0c214984d7a5d9d48da461b50b3387406b1620115243e5d0c65519f3ced4145d",
    SOLOIST_BACKEND: "82e44a92b616922c3f2974fe70fbf3800490e404b6952fc2b0c42938160ce15a",
    PULSE_CAPTURE: "d0e5c02e3406ff2b2d988231429f80a1833302ecbd36ef9f05f090740ef83591",
}
CAPTURE_BUILDS = {
    "2.11.2": (STOCK[PULSE_CAPTURE], 900),
    "2.11.3": ("aefdf9a185bd476e079f646786f712575201349feb44fd385ab4e253e7cd9eb3", 450),
}


def player_id(value: str) -> str:
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        raise argparse.ArgumentTypeError(
            "player ID must contain six colon-separated hexadecimal octets"
        )
    return value.lower()


def digest(blob: bytes) -> str:
    return sha256(blob).hexdigest()


def read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"not a regular file: {path}")
    return path.read_bytes()


def patch_hunks(
    configured_id: str, version: str = "2.11.2"
) -> dict[Path, list[tuple[str, str]]]:
    """Read exact replacement blocks without relying on an external patch executable."""
    hunks: dict[Path, list[tuple[str, str]]] = {}
    path = None
    old: list[str] = []
    new: list[str] = []

    def flush() -> None:
        if old or new:
            if path is None or not old:
                raise ValueError("unexpected empty patch context")
            hunks[path].append(("".join(old), "".join(new)))
            old.clear()
            new.clear()

    latency_ms = CAPTURE_BUILDS[version][1]
    patch = read_regular(PATCH).decode().replace(EXAMPLE_ID, configured_id)
    patch = patch.replace(
        'PULSE_LATENCY_MSEC"] = "900"', f'PULSE_LATENCY_MSEC"] = "{latency_ms}"'
    )
    for line in patch.splitlines(True):
        if line.startswith("--- a/"):
            flush()
            path = Path(line[6:].strip())
            if path not in STOCK or path in hunks:
                raise ValueError("unexpected patch file")
            hunks[path] = []
        elif line.startswith("+++ b/"):
            if Path(line[6:].strip()) != path:
                raise ValueError("patch paths disagree")
        elif line.startswith("@@ "):
            flush()
        elif line.startswith(" ") or line == "\n":
            content = line.removeprefix(" ")
            old.append(content)
            new.append(content)
        elif line.startswith("-"):
            old.append(line[1:])
        elif line.startswith("+"):
            new.append(line[1:])
        else:
            raise ValueError("unexpected patch content")
    flush()
    if set(hunks) != set(STOCK) or not all(hunks.values()):
        raise ValueError("incomplete patch")
    return hunks


def transform(
    blob: bytes, hunks: list[tuple[str, str]], *, reverse: bool = False
) -> bytes:
    text = blob.decode()
    for old, new in reversed(hunks) if reverse else hunks:
        before, after = (new, old) if reverse else (old, new)
        if text.count(before) != 1:
            raise ValueError("source does not match the exact patch context")
        text = text.replace(before, after, 1)
    return text.encode()


def package_root(root: Path | None) -> tuple[Path, str]:
    root = (
        root
        if root is not None
        else Path(distribution("music_assistant").locate_file(""))
    ).resolve(strict=True)
    versions = [
        package.version
        for package in distributions(path=[str(root)])
        if (package.metadata.get("Name") or "").lower().replace("-", "_")
        == "music_assistant"
    ]
    if len(versions) != 1 or versions[0] not in CAPTURE_BUILDS:
        raise ValueError(
            f"expected exactly one MA 2.11.2 or 2.11.3 installation, found {versions}"
        )
    return root, versions[0]


def replace_regular(path: Path, before: bytes, after: bytes) -> None:
    info = path.stat()
    staged_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
            staged_path = Path(staged.name)
            staged.write(after)
            staged.flush()
            os.fchown(staged.fileno(), info.st_uid, info.st_gid)
            os.fchmod(staged.fileno(), info.st_mode & 0o777)
            os.fsync(staged.fileno())
        if read_regular(path) != before:
            raise ValueError(f"source changed during staging: {path}")
        os.replace(staged_path, path)
    finally:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)


def save_backup(path: Path, original: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(original)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)


def install(
    action: str, root: Path, configured_id: str, version: str = "2.11.2"
) -> int:
    files = {}
    backups = {}
    patched = set()
    stock = STOCK | {PULSE_CAPTURE: CAPTURE_BUILDS[version][0]}
    c3_sink = "spotify_connect_" + configured_id.replace(":", "_")
    for relative, hunks in patch_hunks(configured_id, version).items():
        previous_hunks = []
        if relative == SOLOIST_BACKEND and version == "2.11.3":
            previous_hunks.append(hunks)
            hunks = [
                *hunks,
                (
                    "                str(LIVE_SOURCE_INPUT_BURST),\n",
                    (
                        '                "0.45"\n'
                        f'                if self._sink_prefix == "{c3_sink}"\n'
                        '                and self._device_active and self._last_status == "buffering"\n'
                        "                else str(LIVE_SOURCE_INPUT_BURST),\n"
                    ),
                ),
            ]
        if relative == PULSE_CAPTURE and version == "2.11.3":
            previous_hunks.append(hunks)
            resize_fifo = (
                f'        capacity = 16384 if name_prefix == "{c3_sink}" else _FIFO_CAPACITY\n'
                "        _set_fifo_capacity(fifo_path, capacity)\n"
            )
            hunks = [
                *hunks,
                (
                    'env["PULSE_LATENCY_MSEC"] = "450"',
                    'env["PULSE_LATENCY_MSEC"] = "280"',
                ),
                (
                    "        _set_fifo_capacity(fifo_path)\n",
                    resize_fifo,
                ),
                (
                    "def _set_fifo_capacity(fifo_path: Path) -> None:",
                    "def _set_fifo_capacity(fifo_path: Path, capacity: int) -> None:",
                ),
                (
                    "fcntl.F_SETPIPE_SZ, _FIFO_CAPACITY)",
                    "fcntl.F_SETPIPE_SZ, capacity)",
                ),
            ]
            previous_hunks.append(hunks)
            hunks = [*hunks, (resize_fifo, resize_fifo.replace("16384", "8192", 1))]
        path = root / relative
        if not path.resolve().is_relative_to(root):
            raise ValueError("source resolves outside the package root")
        current = read_regular(path)
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if digest(current) == stock[relative]:
            kind, original = "stock", current
        elif (
            relative == SPOTIFY_PROVIDER
            and configured_id.encode() in current
            and digest(current.replace(configured_id.encode(), EXAMPLE_ID.encode()))
            in PREVIOUS_PROVIDERS
        ):
            kind, original = "previous", read_regular(backup)
            if digest(original) != stock[relative]:
                raise ValueError(f"backup drift: {relative}")
        else:
            for variant in (hunks, *previous_hunks):
                try:
                    original = transform(current, variant, reverse=True)
                except ValueError:
                    continue
                kind = "patched" if variant is hunks else "previous"
                break
            else:
                raise ValueError(f"source does not match an exact patch: {relative}")
            if digest(original) != stock[relative]:
                raise ValueError(f"unrecognized source: {relative}")
        candidate = transform(original, hunks)
        compile(candidate, str(relative), "exec")
        if current not in (original, candidate) and kind != "previous":
            raise ValueError(f"unexpected patched source: {relative}")
        if backup.exists() or backup.is_symlink():
            if read_regular(backup) != original:
                raise ValueError(f"backup drift: {relative}")
        elif action != "--rollback":
            backups[backup] = original
        if kind == "patched" or (
            kind == "previous" and relative in (SPOTIFY_PROVIDER, SOLOIST_BACKEND)
        ):
            patched.add(relative)
        files[path] = current, original if action == "--rollback" else candidate
        print(f"{kind}: {relative} {digest(current)}")
    # A complete set of verified backups also permits retrying an interrupted apply.
    if (
        patched
        and patched not in (STOCK.keys(), STOCK.keys() - {PULSE_CAPTURE})
        and backups
        and action != "--rollback"
    ):
        raise ValueError("partial installation; restore it with --rollback")
    if action == "--check":
        return 0 if all(before == after for before, after in files.values()) else 1
    for backup, original in backups.items():
        save_backup(backup, original)
    applied = []
    try:
        for path, (before, after) in files.items():
            if before != after:
                replace_regular(path, before, after)
                applied.append(path)
        for path, (_, expected) in files.items():
            if read_regular(path) != expected:
                raise ValueError(f"post-write check failed: {path}")
    except (OSError, ValueError):
        for path in reversed(applied):
            before, after = files[path]
            replace_regular(path, after, before)
        raise
    print("Files verified. Reload the MA process to activate changed modules.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    for action in ("--check", "--apply", "--rollback"):
        actions.add_argument(action, dest="action", action="store_const", const=action)
    parser.set_defaults(action="--check")
    parser.add_argument("--player-id", required=True, type=player_id)
    parser.add_argument(
        "--root", type=Path, help="site-packages directory, including MA dist-info"
    )
    args = parser.parse_args()
    try:
        root, version = package_root(args.root)
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return install(args.action, root, args.player_id, version)
        finally:
            os.close(descriptor)
    except (OSError, ValueError, SyntaxError, PackageNotFoundError) as err:
        print(f"C3 Music Assistant patch: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
