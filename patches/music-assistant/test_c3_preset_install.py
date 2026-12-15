"""Run the preset transaction only on disposable source and a fake SSH/Docker peer."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import c3_preset_candidate as preset
import c3_preset_install as installer
import c3_volume as volume
import pytest

HERE = Path(__file__).resolve().parent
TARGET = "02:00:00:00:00:42"
OTHER = "02:00:00:00:00:84"
DOCKER_ID = "ab" * 32


@pytest.fixture
def installed(ma_fixture: Path, tmp_path: Path) -> Path:
    root = tmp_path / "fake-site-packages"
    for package, version in (("music_assistant", "2.10.16"), ("aioslimproto", "3.2.3")):
        path = root / f"{package}-{version}.dist-info" / "METADATA"
        path.parent.mkdir(parents=True)
        path.write_text(f"Name: {package}\nVersion: {version}\n")

    for rel in (*volume.STOCK, volume.TRANSPORT):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        stock = (ma_fixture / rel).read_bytes()
        if rel == volume.CLI:
            path.write_bytes(stock)
        elif rel == volume.TRANSPORT:
            path.with_name(path.name + installer.TRANSPORT_STOCK).write_bytes(stock)
            path.write_bytes(preset.target_transport(stock, TARGET))
        else:
            path.with_name(path.name + volume.BACKUP_SUFFIX).write_bytes(stock)
            path.write_bytes(installer.target_volume(rel, stock, TARGET))
        path.chmod(0o640)
    return root


def snapshot(root: Path, *, include_player: bool = True) -> dict[Path, tuple]:
    return {
        path: (path.read_bytes(), path.stat().st_mode, path.stat().st_ino)
        for path in root.rglob("*")
        if path.is_file() and (include_player or path != root / volume.TRANSPORT)
    }


def restore_player_inode_is_allowed(root: Path, before: dict[Path, tuple]) -> None:
    player = root / volume.TRANSPORT
    after = snapshot(root)
    assert after.keys() == before.keys()
    for path in after:
        assert after[path][:2] == before[path][:2]
        if path != player:
            assert after[path][2] == before[path][2]


def test_apply_check_rollback_preserves_all_other_bytes_and_inodes(
    installed: Path,
) -> None:
    before = snapshot(installed)
    player = installed / volume.TRANSPORT
    stock = player.with_name(player.name + installer.TRANSPORT_STOCK).read_bytes()
    expected = preset.candidate(stock, player.read_bytes(), TARGET)

    assert installer.install("--check", installed, TARGET) == 1
    assert snapshot(installed) == before
    assert installer.install("--apply", installed, TARGET) == 0
    assert installer.install("--check", installed, TARGET) == 0
    assert player.read_bytes() == expected
    assert player.stat().st_mode == before[player][1]
    assert snapshot(installed, include_player=False) == {
        path: value for path, value in before.items() if path != player
    }
    candidate_snapshot = snapshot(installed)
    assert installer.install("--apply", installed, TARGET) == 0
    assert snapshot(installed) == candidate_snapshot

    assert installer.install("--rollback", installed, TARGET) == 0
    assert installer.install("--check", installed, TARGET) == 1
    restore_player_inode_is_allowed(installed, before)
    snapshot_after = snapshot(installed)
    assert installer.install("--rollback", installed, TARGET) == 0
    assert snapshot(installed) == snapshot_after


@pytest.mark.parametrize(
    "bad",
    (
        "cli",
        "other-mac",
        "missing-stock",
        "short-source",
        "mixed-volume",
        "volume-backup",
        "volume-other-target",
    ),
)
def test_refuse_drift_without_mutation(installed: Path, bad: str) -> None:
    player = installed / volume.TRANSPORT
    v = installed / volume.SPOTIFY
    vbackup = v.with_name(v.name + volume.BACKUP_SUFFIX)
    target = TARGET
    if bad == "cli":
        (installed / volume.CLI).write_bytes(b"# drift")
    elif bad == "other-mac":
        target = OTHER
    elif bad == "missing-stock":
        player.with_name(player.name + installer.TRANSPORT_STOCK).unlink()
    elif bad == "short-source":
        player.write_bytes(player.read_bytes()[:64])
    elif bad == "mixed-volume":
        v.write_bytes(vbackup.read_bytes())
    elif bad == "volume-backup":
        vbackup.write_bytes(b"# drift")
    elif bad == "volume-other-target":
        v.write_bytes(
            installer.target_volume(volume.SPOTIFY, vbackup.read_bytes(), OTHER)
        )
    before = snapshot(installed)
    for action in installer.ACTIONS:
        with pytest.raises((ValueError, OSError)):
            installer.install(action, installed, target)
        assert snapshot(installed) == before


def test_partial_temp_write_never_replaces_source(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = snapshot(installed)
    original_temp = volume.NamedTemporaryFile

    class ShortWrite:
        def __init__(self, **kwargs):
            self.temp = original_temp(**kwargs)

        def __enter__(self):
            self.staged = self.temp.__enter__()
            return self

        def __exit__(self, *args):
            return self.temp.__exit__(*args)

        def write(self, data: bytes):
            self.staged.write(data[:32])
            raise OSError(errno.ENOSPC, "fixture partial temporary write")

    monkeypatch.setattr(volume, "NamedTemporaryFile", ShortWrite)
    with pytest.raises(OSError, match="partial temporary write"):
        installer.install("--apply", installed, TARGET)
    assert snapshot(installed) == before


def test_failure_reported_after_rename_restores_previous_source(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = snapshot(installed)
    original = volume.replace_regular
    calls = []

    def interrupted(path: Path, old: bytes, new: bytes):
        calls.append(path)
        original(path, old, new)
        if len(calls) == 1:
            raise OSError(errno.EIO, "fixture failure after rename")

    monkeypatch.setattr(volume, "replace_regular", interrupted)
    with pytest.raises(OSError, match="failure after rename"):
        installer.install("--apply", installed, TARGET)
    assert calls == [installed / volume.TRANSPORT] * 2
    restore_player_inode_is_allowed(installed, before)


def test_failed_postcheck_restores_only_player(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = installed / volume.TRANSPORT
    before = snapshot(installed)
    changed = installed / volume.BACKEND
    original = volume.replace_regular

    def external_update(path: Path, old: bytes, new: bytes):
        original(path, old, new)
        changed.write_bytes(b"# fixture external write")

    monkeypatch.setattr(volume, "replace_regular", external_update)
    with pytest.raises(ValueError, match="companion file drifted"):
        installer.install("--apply", installed, TARGET)
    after = snapshot(installed)
    assert after[player][:2] == before[player][:2]
    assert after[changed][0] == b"# fixture external write"
    assert after.keys() == before.keys()
    assert all(after[p] == before[p] for p in before if p not in (player, changed))


def test_external_player_drift_is_not_overwritten(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = installed / volume.TRANSPORT
    original = volume.replace_regular

    def external_update(path: Path, old: bytes, new: bytes):
        original(path, old, new)
        path.write_bytes(b"# fixture external write")

    monkeypatch.setattr(volume, "replace_regular", external_update)
    with pytest.raises(ValueError, match="restore not verified"):
        installer.install("--apply", installed, TARGET)
    assert player.read_bytes() == b"# fixture external write"


FAKE_SSH = """import json, os, shlex, subprocess, sys
from pathlib import Path
assert "StrictHostKeyChecking=yes" in sys.argv
assert "BatchMode=yes" in sys.argv
assert sys.argv[-2] == "fixture-only-host"
identity = os.environ["FIXTURE_DOCKER_ID"]
cmd = shlex.split(sys.argv[-1])
log = Path(os.environ["FIXTURE_DOCKER_LOG"])
with log.open("a") as out:
    print(json.dumps(cmd), file=out)
if cmd[:2] == ["docker", "inspect"]:
    assert cmd[-1] == "fixture-ma"
    print(identity)
    sys.exit(0)
if cmd[:2] == ["docker", "restart"]:
    assert cmd[2:] == [identity]
    if os.environ.get("FIXTURE_RESTART_FAIL"):
        print("fixture restart failed", file=sys.stderr)
        sys.exit(1)
    print(identity)
    sys.exit(0)
assert cmd[:4] == ["docker", "exec", "-i", identity]
assert cmd[4:7] == ["/app/venv/bin/python", "-B", "-"]
assert cmd[7] in ("--apply", "--rollback", "--check")
assert cmd[8] == os.environ["FIXTURE_MAC"]
if os.environ.get("FIXTURE_DOCKER_DOWN") and len(log.read_text().splitlines()) > 3:
    print("fixture container stopped", file=sys.stderr)
    sys.exit(1)
sys.exit(subprocess.run(
    [sys.executable, "-B", "-", *cmd[7:]], cwd=os.environ["FIXTURE_ROOT"], check=False
).returncode)
"""


@pytest.fixture
def wrapper(installed: Path, tmp_path: Path) -> tuple:
    stub = tmp_path / "ssh"
    log = tmp_path / "commands.jsonl"
    stub.write_text(f"#!{sys.executable}\n" + FAKE_SSH)
    stub.chmod(0o700)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FIXTURE_DOCKER_ID": DOCKER_ID,
        "FIXTURE_DOCKER_LOG": str(log),
        "FIXTURE_MAC": TARGET,
        "FIXTURE_ROOT": str(installed),
    }

    def run(*args: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        log.unlink(missing_ok=True)
        output = subprocess.run(
            [
                sys.executable,
                "-B",
                str(HERE / "c3_preset_install.py"),
                "--host",
                "fixture-only-host",
                "--container",
                "fixture-ma",
                "--player-mac",
                TARGET,
                *args,
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=7,
            check=False,
        )
        return output, [json.loads(row) for row in log.read_text().splitlines()]

    return run, env


def test_wrapper_checks_before_restart_and_never_uses_alias_for_mutation(
    installed: Path, wrapper: tuple
) -> None:
    run, _ = wrapper
    result, cmds = run("--check")
    assert result.returncode == 1 and "transport-only" in result.stdout
    assert [cmd[1] for cmd in cmds] == ["inspect", "exec"]

    result, cmds = run("--apply", "--restart")
    assert result.returncode == 0 and "C3 preset disk state: presets" in result.stdout
    assert [cmd[1] for cmd in cmds] == ["inspect", "exec", "restart"]
    assert cmds[-1] == ["docker", "restart", DOCKER_ID]
    assert installer.install("--check", installed, TARGET) == 0

    result, cmds = run("--rollback")
    assert result.returncode == 0 and "transport-only" in result.stdout
    assert [cmd[1] for cmd in cmds] == ["inspect", "exec"]
    assert installer.install("--check", installed, TARGET) == 1

    (installed / volume.BACKEND).write_bytes(b"# drift")
    result, cmds = run("--apply", "--restart")
    assert result.returncode == 2 and "expected exact volume bridge" in result.stderr
    assert [cmd[1] for cmd in cmds] == ["inspect", "exec"]


@pytest.mark.parametrize("down", (False, True))
def test_restart_failure_reports_disk_only_without_retry_rollback_or_new_target(
    installed: Path, wrapper: tuple, down: bool
) -> None:
    run, env = wrapper
    env["FIXTURE_RESTART_FAIL"] = "1"
    if down:
        env["FIXTURE_DOCKER_DOWN"] = "1"
    before = snapshot(installed, include_player=False)
    result, cmds = run("--apply", "--restart")
    assert result.returncode == installer.RESTART_FAILED
    assert "running code is unknown" in result.stderr
    assert [cmd[1] for cmd in cmds] == ["inspect", "exec", "restart", "exec"]
    assert cmds[-1][-2] == "--check" and cmds[-1][3] == DOCKER_ID
    assert result.stdout.count("C3 preset disk state: presets") == (1 if down else 2)
    assert snapshot(installed, include_player=False) == before
    assert installer.install("--check", installed, TARGET) == 0
