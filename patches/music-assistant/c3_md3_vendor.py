"""Private, byte-pinned MD3 wheel loader; never installs into the shared venv."""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import re
import stat
import sys
import sysconfig
import zipfile
from importlib.metadata import distribution, version
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

DIR = "c3-md3-vendor-v1"
WHEEL_SHA = "a6d593565d13d7bf8f606ab01266f57f89a6da79c5532d3b218795e73a1f79d2"
APACHE_SHA = "e662e6c2fc7ba7bc613c7e4ddf852d4ad3fcc05faead7cbe16b1dac67b55f426"
TREE_SHA = "d7cb8a41bf6d94c07a1d4661af70bdf5046e79cf5e25def248b50ad7b3107904"
WHEEL_SIZE, APACHE_SIZE, TREE_SIZE, TREE_COUNT = 245240, 10756, 707087, 58
APACHE = "GOOGLE-APACHE-2.0"
USEFUL_NAME = re.compile(r"[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._-]+)*", re.ASCII)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(blobs: dict[str, bytes]) -> None:
    if len(blobs) != TREE_COUNT or sum(map(len, blobs.values())) != TREE_SIZE:
        raise ValueError("Unverified Material Vibrant file inventory")
    tree = "".join(
        f"{name}\0{len(blob)}\0{_sha(blob)}\n" for name, blob in sorted(blobs.items())
    )
    if _sha(tree.encode()) != TREE_SHA:
        raise ValueError("Unverified Material Vibrant file contents")


def _safe_name(name: str) -> bool:
    return (
        USEFUL_NAME.fullmatch(name) is not None
        and not {".", ".."}.intersection(name.split("/"))
        and name.split("/", 1)[0]
        in ("materialyoucolor", "materialyoucolor-3.1.0.dist-info")
    )


def unpack(wheel: bytes, apache: bytes) -> dict[str, bytes]:
    if len(wheel) != WHEEL_SIZE or _sha(wheel) != WHEEL_SHA:
        raise ValueError("Unrecognized CPython 3.14 Material Vibrant wheel")
    if len(apache) != APACHE_SIZE or _sha(apache) != APACHE_SHA:
        raise ValueError("Unrecognized Google Material Color Utilities license")
    blobs = {APACHE: apache}
    with zipfile.ZipFile(BytesIO(wheel)) as archive:
        for entry in archive.infolist():
            name = entry.filename.rstrip("/")
            if (
                not _safe_name(name)
                or name in blobs
                or entry.file_size > TREE_SIZE
                or stat.S_ISLNK(entry.external_attr >> 16)
            ):
                raise ValueError("Unsafe member in the pinned Material Vibrant wheel")
            if not entry.is_dir():
                blobs[name] = archive.read(entry)
    _manifest(blobs)
    return blobs


def _directory(path: Path, mode: int = 0o700) -> None:
    meta = path.lstat()
    if (
        not stat.S_ISDIR(meta.st_mode)
        or meta.st_uid != os.geteuid()
        or stat.S_IMODE(meta.st_mode) != mode
    ):
        raise ValueError("Unsafe Material Vibrant private vendor directory")


def verify(root: Path) -> None:
    _directory(root)
    if root.absolute() != root.resolve(strict=True):
        raise ValueError("Material Vibrant vendor directory is not canonical")
    blobs: dict[str, bytes] = {}
    total = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        for name in dirs:
            subdir = Path(folder) / name
            _directory(subdir)
            if not _safe_name(subdir.relative_to(root).as_posix()) or not any(
                subdir.iterdir()
            ):
                raise ValueError("Unverified Material Vibrant directory shape")
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if rel != APACHE and not _safe_name(rel):
                raise ValueError("Unknown Material Vibrant vendor file")
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or total + info.st_size > TREE_SIZE
                or len(blobs) >= TREE_COUNT
            ):
                raise ValueError("Unsafe Material Vibrant vendor file")
            fd = os.open(
                path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            with os.fdopen(fd, "rb") as file:
                found = os.fstat(file.fileno())
                if (found.st_dev, found.st_ino, found.st_ctime_ns) != (
                    info.st_dev,
                    info.st_ino,
                    info.st_ctime_ns,
                ):
                    raise ValueError("Changed Material Vibrant vendor file")
                data = file.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ValueError("Changed Material Vibrant vendor file length")
            blobs[rel] = data
            total += len(data)
    _manifest(blobs)


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _promote(before: Path, after: Path) -> None:
    # Linux glibc sandbox only: never replace even an unexpected empty folder.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(before), -100, os.fsencode(after), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def install(root: Path, wheel: bytes, apache: bytes) -> None:
    blobs = unpack(wheel, apache)
    if os.path.lexists(root):
        raise ValueError(
            "Material Vibrant vendor already exists; reviewed cleanup required"
        )
    with TemporaryDirectory(prefix=".c3-md3-stage.", dir=root.parent) as tmp:
        staged = Path(tmp) / DIR
        staged.mkdir(mode=0o700)
        for name, blob in blobs.items():
            dest = staged / name
            for folder in reversed(dest.parent.relative_to(staged).parents):
                if folder != Path("."):
                    (staged / folder).mkdir(mode=0o700, exist_ok=True)
            dest.parent.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(
                dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "wb") as file:
                file.write(blob)
                file.flush()
                os.fsync(file.fileno())
        verify(staged)
        for folder, _, _ in os.walk(staged, topdown=False):
            _sync_dir(Path(folder))
        if os.path.lexists(root):
            raise ValueError("Material Vibrant vendor appeared during staging")
        _promote(staged, root)
        _sync_dir(root.parent)


def _inside(root: Path, obj: object) -> bool:
    paths = [getattr(obj, "__file__", None), *getattr(obj, "__path__", ())]
    paths = [p for p in paths if p is not None]
    return bool(paths) and all(
        Path(p).resolve(strict=True).is_relative_to(root) for p in paths
    )


def _loaded(root: Path) -> bool:
    return all(
        _inside(root, obj)
        for name, obj in tuple(sys.modules.items())
        if name == "materialyoucolor" or name.startswith("materialyoucolor.")
    )


def activate(root: Path, prove: Callable[[], bool]) -> bool:
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 14)
        or sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sysconfig.get_config_var("SOABI") != "cpython-314-x86_64-linux-gnu"
        or os.confstr("CS_GNU_LIBC_VERSION") != "glibc 2.41"
    ):
        raise ValueError("Unrecognized runtime for pinned Material Vibrant wheel")
    verify(root)
    if not _loaded(root):
        raise ValueError(
            "Material Vibrant dependency is already loaded outside its private tree"
        )
    before = sys.dont_write_bytecode
    prior_path = sys.path[:]
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(root))
        metadata = distribution("materialyoucolor").locate_file("")
        valid = (
            isinstance(metadata, Path)
            and metadata.resolve() == root
            and prove()
            and "materialyoucolor.quantize.celebi" in sys.modules
            and _loaded(root)
        )
    finally:
        sys.path[:] = prior_path
        sys.dont_write_bytecode = before
    verify(root)
    if valid and prove():
        verify(root)
        return _loaded(root)
    return False


def prove_vibrant(extractor: Any) -> bool:
    from PIL import Image

    if version("Pillow") != "13.0.0":
        return False
    expected = extractor.roles_for_seed(0xFF9A1759)
    if (expected.surface, expected.primary, expected.tertiary) != (
        (33, 2, 25),
        (255, 136, 181),
        (162, 162, 255),
    ):
        return False
    sample = Image.new("RGBA", (36, 36), (1, 150, 255, 0))
    sample.paste((154, 23, 89, 255), (6, 6, 30, 30))
    data = BytesIO()
    sample.save(data, "PNG")
    return extractor.vibrant_from_artwork(data.getvalue()) == expected
