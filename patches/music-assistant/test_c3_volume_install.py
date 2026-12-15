"""Check the staged installer using a temporary copy of the exact source."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import c3_transport
import c3_volume as stage

HERE = Path(__file__).resolve().parent


def transport(ma_fixture: Path) -> bytes:
    stock = (ma_fixture / stage.TRANSPORT).read_bytes()
    assert stage.digest(stock) == c3_transport.STOCK
    candidate = stock.replace(
        c3_transport.ANCHOR, c3_transport.ANCHOR + c3_transport.ROUTE, 1
    )
    assert stage.digest(candidate) == stage.TRANSPORT_HASH
    return candidate


@pytest.fixture
def root(tmp_path: Path, ma_fixture: Path) -> Path:
    for name, version in (("music_assistant", "2.10.16"), ("aioslimproto", "3.2.3")):
        path = tmp_path / f"{name}-{version}.dist-info" / "METADATA"
        path.parent.mkdir()
        path.write_text(f"Name: {name}\nVersion: {version}\n")
    for rel in (*stage.STOCK, stage.TRANSPORT):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            transport(ma_fixture)
            if rel == stage.TRANSPORT
            else (ma_fixture / rel).read_bytes()
        )
        path.chmod(0o640)
    return tmp_path


def run(root: Path, action: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-", action],
        cwd=root,
        text=True,
        input=(HERE / "c3_volume.py").read_text(),
        capture_output=True,
        timeout=5,
        check=False,
    )


def test_apply_recheck_rollback(root: Path) -> None:
    transport_before = (root / stage.TRANSPORT).read_bytes()
    assert run(root, "--check").returncode == 1
    assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))
    assert run(root, "--apply").returncode == 0
    assert run(root, "--check").returncode == 0
    assert run(root, "--apply").returncode == 0
    for rel, expected in stage.CANDIDATE.items():
        path = root / rel
        assert stage.digest(path.read_bytes()) == expected
        assert path.stat().st_mode & 0o777 == 0o640
    assert (root / stage.TRANSPORT).read_bytes() == transport_before
    assert run(root, "--rollback").returncode == 0
    assert run(root, "--rollback").returncode == 0
    for rel, expected in stage.STOCK.items():
        assert stage.digest((root / rel).read_bytes()) == expected
    assert (root / stage.TRANSPORT).read_bytes() == transport_before


def test_reject_drift_without_changes(root: Path) -> None:
    path = root / stage.SPOTIFY
    orig = path.read_bytes()
    path.write_bytes(orig + b"\n# drift")
    assert run(root, "--apply").returncode == 2
    assert stage.digest((root / stage.SLIM).read_bytes()) == stage.STOCK[stage.SLIM]
    path.write_bytes(orig)
    transport_path = root / stage.TRANSPORT
    transport_path.write_bytes(transport_path.read_bytes() + b"\n# drift")
    assert run(root, "--apply").returncode == 2
    assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))


def test_restore_known_partial_install(root: Path, ma_fixture: Path) -> None:
    assert run(root, "--apply").returncode == 0
    (root / stage.SPOTIFY).write_bytes((ma_fixture / stage.SPOTIFY).read_bytes())
    assert run(root, "--check").returncode == 2
    assert run(root, "--apply").returncode == 2
    assert run(root, "--rollback").returncode == 0
    assert run(root, "--check").returncode == 1


def test_restore_first_file_when_second_fails(root: Path) -> None:
    before = {rel: (root / rel).read_bytes() for rel in stage.CANDIDATE}
    original_replace = stage.replace_regular

    def fail_second(path: Path, old: bytes, new: bytes) -> None:
        if path == root / stage.SPOTIFY:
            raise OSError("test I/O failure")
        original_replace(path, old, new)

    with (
        patch.object(stage, "replace_regular", side_effect=fail_second),
        pytest.raises(OSError, match="test I/O failure"),
    ):
        stage.install("--apply", root)
    for rel, expected in before.items():
        assert (root / rel).read_bytes() == expected
