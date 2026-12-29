"""Exercise the guarded 2.11.2 installer against exact offline package sources."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import c3_volume_2_11_2 as stage
import pytest
from test_c3_volume_2_11_2 import methods

PLAYER = "02:1a:2b:3c:4d:5e"
OTHER = "02:1a:2b:3c:4d:6f"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    if not (fixture := os.getenv("MA_2112_FIXTURE")):
        pytest.skip(
            "set MA_2112_FIXTURE to unmodified Music Assistant 2.11.2 package source"
        )
    metadata = tmp_path / "music_assistant-2.11.2.dist-info" / "METADATA"
    metadata.parent.mkdir()
    metadata.write_text("Name: music_assistant\nVersion: 2.11.2\n")
    for relative, expected in stage.STOCK.items():
        blob = (Path(fixture) / relative).read_bytes()
        assert stage.digest(blob) == expected
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        path.chmod(0o640)
    return tmp_path


def run(root: Path, action: str, player: str = PLAYER) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(stage.__file__)),
            action,
            "--root",
            str(root),
            "--player-id",
            player,
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


def snapshot(root: Path) -> dict:
    return {relative: (root / relative).read_bytes() for relative in stage.STOCK}


def test_apply_check_and_rollback_preserve_sources_and_modes(root: Path):
    before = snapshot(root)
    assert run(root, "--check").returncode == 1
    assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))
    assert run(root, "--apply", PLAYER.upper()).returncode == 0
    assert run(root, "--check").returncode == 0
    assert run(root, "--apply").returncode == 0
    result = subprocess.run(
        ["patch", "--batch", "--dry-run", "--reverse", "-p1", "-d", str(root)],
        input=stage.PATCH.read_bytes().replace(
            stage.EXAMPLE_ID.encode(), PLAYER.encode()
        ),
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for relative in stage.STOCK:
        path = root / relative
        assert path.stat().st_mode & 0o777 == 0o640
        assert (
            path.with_name(path.name + stage.BACKUP_SUFFIX).read_bytes()
            == before[relative]
        )
        if relative != Path(
            "music_assistant/providers/spotify_connect/soloist/backend.py"
        ):
            assert PLAYER.encode() in path.read_bytes()
            assert stage.EXAMPLE_ID.encode() not in path.read_bytes()
    assert run(root, "--rollback").returncode == 0
    assert run(root, "--rollback").returncode == 0
    assert snapshot(root) == before
    assert run(root, "--check").returncode == 1


@pytest.mark.parametrize(
    "problem", ["version", "source", "backup", "symlink", "player-id"]
)
def test_unknown_inputs_are_rejected_without_writes(root: Path, problem: str):
    path = root / next(iter(stage.STOCK))
    player = PLAYER
    if problem == "version":
        metadata = root / "music_assistant-2.11.2.dist-info" / "METADATA"
        metadata.write_text("Name: music_assistant\nVersion: 2.11.4\n")
    elif problem == "source":
        path.write_bytes(path.read_bytes() + b"\n# unrelated edit\n")
    elif problem == "backup":
        path.with_name(path.name + stage.BACKUP_SUFFIX).write_bytes(
            b"not the stock module"
        )
    elif problem == "symlink":
        target = root / "unexpected-source.py"
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)
    else:
        player = "02:11:22:33:44:55;unexpected"
    before = snapshot(root)
    result = run(root, "--apply", player)
    assert result.returncode == 2
    expected = {
        "version": "expected exactly one MA 2.11.2",
        "source": "source",
        "backup": "backup drift",
        "symlink": "not a regular file",
        "player-id": "player ID must contain",
    }
    assert expected[problem] in result.stderr
    assert snapshot(root) == before
    if problem != "backup":
        assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))


def test_existing_candidate_and_partial_install_have_safe_rollback(root: Path):
    before = snapshot(root)
    for relative, hunks in stage.patch_hunks(PLAYER).items():
        (root / relative).write_bytes(stage.transform(before[relative], hunks))
    assert run(root, "--check").returncode == 0
    assert run(root, "--check", OTHER).returncode == 2
    assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))
    first = next(iter(stage.STOCK))
    (root / first).write_bytes(before[first])
    assert run(root, "--check").returncode == 2
    assert run(root, "--apply").returncode == 2
    assert run(root, "--rollback").returncode == 0
    assert snapshot(root) == before


def test_apply_resumes_after_interruption_with_verified_backups(root: Path):
    before = snapshot(root)
    interrupted = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os
import sys
from pathlib import Path
import c3_volume_2_11_2 as stage

replace = stage.replace_regular

def replace_then_exit(path, before, after):
    replace(path, before, after)
    os._exit(73)

stage.replace_regular = replace_then_exit
stage.install("--apply", Path(sys.argv[1]), sys.argv[2])
""",
            str(root),
            PLAYER,
        ],
        cwd=Path(stage.__file__).parent,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert interrupted.returncode == 73, interrupted.stderr
    partial = snapshot(root)
    assert sum(data != before[path] for path, data in partial.items()) == 1
    backup = next(root.rglob("*" + stage.BACKUP_SUFFIX))
    moved = backup.rename(root / "withheld-backup")
    assert run(root, "--check").returncode == 2
    assert run(root, "--apply").returncode == 2
    assert snapshot(root) == partial
    assert not backup.exists()
    moved.rename(backup)
    assert run(root, "--check").returncode == 1
    assert run(root, "--apply").returncode == 0
    assert run(root, "--check").returncode == 0
    assert run(root, "--rollback").returncode == 0
    assert snapshot(root) == before


def test_backup_stays_unpublished_when_sync_fails(root: Path, monkeypatch):
    def fail_sync(_fd):
        raise OSError("simulated sync failure")

    monkeypatch.setattr(stage.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="simulated sync failure"):
        stage.install("--apply", root, PLAYER)
    assert not list(root.rglob("*" + stage.BACKUP_SUFFIX))


def test_upgrade_only_replaces_the_capture_helper(root: Path):
    for relative, hunks in stage.patch_hunks(PLAYER).items():
        if relative != stage.PULSE_CAPTURE:
            path = root / relative
            path.write_bytes(stage.transform(path.read_bytes(), hunks))
    previous = snapshot(root)
    assert run(root, "--check").returncode == 1
    assert run(root, "--apply").returncode == 0
    assert run(root, "--check").returncode == 0
    current = snapshot(root)
    assert [path for path in current if current[path] != previous[path]] == [
        stage.PULSE_CAPTURE
    ]


def test_2113_upgrades_the_previous_capture_patch_and_rolls_back(root: Path):
    if not (fixture := os.getenv("MA_2113_FIXTURE")):
        pytest.skip(
            "set MA_2113_FIXTURE to unmodified Music Assistant 2.11.3 package source"
        )
    metadata = root / "music_assistant-2.11.2.dist-info" / "METADATA"
    metadata.write_text("Name: music_assistant\nVersion: 2.11.3\n")
    for relative in stage.STOCK:
        (root / relative).write_bytes((Path(fixture) / relative).read_bytes())
    before = snapshot(root)
    for relative, hunks in stage.patch_hunks(PLAYER, "2.11.3").items():
        (root / relative).write_bytes(stage.transform(before[relative], hunks))
    assert run(root, "--check").returncode == 1
    assert run(root, "--apply").returncode == 0
    assert run(root, "--check").returncode == 0
    installed = (root / stage.PULSE_CAPTURE).read_text()
    assert 'env["PULSE_LATENCY_MSEC"] = "280"' in installed
    c3_capacity = (
        'if name_prefix == "spotify_connect_02_1a_2b_3c_4d_5e" else _FIFO_CAPACITY'
    )
    assert f"8192 {c3_capacity}" in installed
    assert "fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, capacity)" in installed
    capture = root / stage.PULSE_CAPTURE
    capture.write_text(installed.replace(f"8192 {c3_capacity}", f"16384 {c3_capacity}"))
    assert run(root, "--check").returncode == 1
    prior = snapshot(root)
    assert run(root, "--apply").returncode == 0
    assert run(root, "--check").returncode == 0
    assert capture.read_text() == installed
    assert [path for path, data in snapshot(root).items() if data != prior[path]] == [
        stage.PULSE_CAPTURE
    ]
    assert run(root, "--rollback").returncode == 0
    assert snapshot(root) == before


def test_2113_limits_read_ahead_only_while_direct_c3_is_buffering(root: Path):
    if not (fixture := os.getenv("MA_2113_FIXTURE")):
        pytest.skip("set MA_2113_FIXTURE to unmodified Music Assistant 2.11.3 sources")
    for relative in stage.STOCK:
        (root / relative).write_bytes((Path(fixture) / relative).read_bytes())
    for relative, hunks in stage.patch_hunks(PLAYER, "2.11.3").items():
        path = root / relative
        path.write_bytes(stage.transform(path.read_bytes(), hunks))
    assert stage.install("--apply", root, PLAYER, "2.11.3") == 0
    backend = root / stage.SOLOIST_BACKEND
    get_source = methods(
        backend,
        ["get_stream_source"],
        {
            "BackendStreamSource": SimpleNamespace,
            "StreamType": SimpleNamespace(NAMED_PIPE="pipe"),
            "LIVE_SOURCE_INPUT_BURST": 0.5,
        },
    )["get_stream_source"]

    def burst(player: str, status: str) -> str:
        daemon = SimpleNamespace(
            _sink=SimpleNamespace(fifo_path="test.pcm"),
            _server=SimpleNamespace(generation=1),
            _sink_generation=1,
            _sink_prefix="spotify_connect_" + player.replace(":", "_"),
            _last_status=status,
            _device_active=True,
        )
        return asyncio.run(get_source(daemon)).extra_input_args[-1]

    assert burst(PLAYER, "buffering") == "0.45"
    assert burst(PLAYER, "playing") == "0.5"
    assert burst(OTHER, "buffering") == "0.5"
    assert stage.install("--check", root, PLAYER, "2.11.3") == 0


def test_write_failure_restores_previously_replaced_modules(root: Path, monkeypatch):
    before = snapshot(root)
    second = list(stage.patch_hunks(PLAYER))[1]
    replace = stage.replace_regular

    def fail_second(path, previous, updated):
        if path == root / second:
            raise OSError("test write failure")
        replace(path, previous, updated)

    monkeypatch.setattr(stage, "replace_regular", fail_second)
    with pytest.raises(OSError, match="test write failure"):
        stage.install("--apply", root, PLAYER)
    assert snapshot(root) == before
