"""Disposable disk/SSH tests for the pinned C3 MA palette installer."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import c3_palette_install as install
import c3_palette_stage as stage
import c3_preset_install as connection
import c3_transport as transport
import c3_volume as volume
import pytest

ID = "0a" * 32
OTHER = "1b" * 32


@pytest.fixture
def stack(ma_fixture: Path, tmp_path: Path) -> NS:
    root = tmp_path / "packages"
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    settings = data / "settings.json"
    settings.write_text("untouched fixture setting\n")
    unrelated = data / ".c3-palette-pair"
    unrelated.write_text("unrelated placeholder, do not inspect or edit\n")
    player = (ma_fixture / volume.TRANSPORT).read_bytes()
    sources = {
        volume.CLI: (ma_fixture / volume.CLI).read_bytes(),
        volume.TRANSPORT: player.replace(
            transport.ANCHOR, transport.ANCHOR + transport.ROUTE
        ),
        volume.TRANSPORT.with_name("player.py.c3-backup"): player,
    }
    for path, generator in connection.VOLUME_GENERATORS.items():
        stock = (ma_fixture / path).read_bytes()
        sources[path] = generator(stock.decode()).encode()
        sources[path.with_name(path.name + volume.BACKUP_SUFFIX)] = stock
    for path, source in sources.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(source)
        file.chmod(0o644)
    offline_stage = tmp_path / "draft"
    assert (
        stage.stage(root, offline_stage, deployed_c3_baseline=True) == install.CANDIDATE
    )
    bundle = {p: (offline_stage / p).read_bytes() for p in install.FILES}
    return NS(
        root=root,
        data=data,
        bundle=bundle,
        provider=root / install.PROVIDER,
        backup=data / install.BACKUP_DIR / install.BACKUP_FILE,
        sources=sources,
        settings=settings,
        pairing=unrelated,
    )


def test_exact_apply_noop_and_rollback_preserve_sources(stack: NS, capsys) -> None:
    k = (stack.root, stack.data)
    assert install.action_at("check", *k) == 0
    assert not stack.backup.exists()
    assert install.action_at("apply", *k, stack.bundle) == 0
    assert (
        volume.digest(stack.provider.read_bytes())
        == install.CANDIDATE[install.PROVIDER]
    )
    assert stack.backup.read_bytes() == stack.sources[install.PROVIDER]
    assert stack.backup.stat().st_mode & 0o777 == 0o600
    assert stack.provider.stat().st_mode & 0o777 == 0o644
    first_change = stack.provider.stat().st_mtime_ns
    assert install.action_at("apply", *k, stack.bundle) == 0
    assert stack.provider.stat().st_mtime_ns == first_change
    assert install.action_at("rollback", *k) == 0
    assert stack.provider.read_bytes() == stack.sources[install.PROVIDER]
    assert not any((stack.root / p).exists() for p in stage.HELPERS)
    assert install.action_at("rollback", *k) == 0
    assert all((stack.root / p).read_bytes() == b for p, b in stack.sources.items())
    assert stack.settings.read_text() == "untouched fixture setting\n"
    assert (
        stack.pairing.read_text() == "unrelated placeholder, do not inspect or edit\n"
    )
    assert capsys.readouterr().out.splitlines() == [
        "C3 palette disk: volume-v2; changed=0; provider-changed=0",
        "C3 palette disk: palette; changed=1; provider-changed=1",
        "C3 palette disk: palette; changed=0; provider-changed=0",
        "C3 palette disk: volume-v2; changed=1; provider-changed=1",
        "C3 palette disk: volume-v2; changed=0; provider-changed=0",
    ]


@pytest.mark.parametrize("rel", install.FILES)
@pytest.mark.parametrize("after", (False, True))
def test_apply_rolls_back_exact_own_files_on_interruption(
    stack: NS, rel: Path, after: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_write = install.write_file
    triggered = False

    def fail(path, *args):
        nonlocal triggered
        if path == stack.root / rel and not triggered:
            triggered = True
            if after:
                original_write(path, *args)
            raise OSError("simulated interruption")
        original_write(path, *args)

    monkeypatch.setattr(install, "write_file", fail)
    with pytest.raises(OSError, match="simulated interruption"):
        install.action_at("apply", stack.root, stack.data, stack.bundle)
    assert triggered and install.inspect_disk(stack.root).kind == "volume-v2"
    assert stack.backup.read_bytes() == stack.sources[install.PROVIDER]


def test_partial_rollback_does_not_change_provider(stack: NS, capsys) -> None:
    install.backup_at(stack.data, stack.sources[install.PROVIDER])
    child = stage.HELPERS[0]
    (stack.root / child).write_bytes(stack.bundle[child])
    k = (stack.root, stack.data)
    assert install.action_at("check", *k) == install.REFUSED
    with pytest.raises(ValueError, match="known partial"):
        install.action_at("apply", *k, stack.bundle)
    assert install.action_at("rollback", *k) == 0
    assert (
        capsys.readouterr()
        .out.splitlines()[-1]
        .endswith("changed=1; provider-changed=0")
    )
    assert install.inspect_disk(stack.root).kind == "volume-v2"


def test_refuses_any_drift_and_bad_backup(stack: NS) -> None:
    k = (stack.root, stack.data)
    with pytest.raises(ValueError, match="unverified palette staged file"):
        install.action_at("apply", *k, stack.bundle | {install.PROVIDER: b"bogus"})
    assert not stack.backup.exists()
    install.action_at("apply", *k, stack.bundle)
    stack.backup.chmod(0o644)
    with pytest.raises(ValueError, match="unsafe palette rollback file"):
        install.action_at("rollback", *k)
    stack.backup.chmod(0o600)
    stack.backup.unlink()
    with pytest.raises(FileNotFoundError):
        install.action_at("rollback", *k)
    stack.backup.write_bytes(stack.sources[install.PROVIDER])
    stack.backup.chmod(0o600)
    stock = stack.root / volume.SPOTIFY
    stock.write_bytes(b"companion drift")
    with pytest.raises(ValueError, match="unexpected source digest"):
        install.action_at("rollback", *k)
    stock.write_bytes(stack.sources[volume.SPOTIFY])
    helper = stack.root / stage.HELPERS[0]
    helper.write_bytes(b"unknown helper")
    with pytest.raises(ValueError, match="unexpected source digest"):
        install.action_at("rollback", *k)
    assert helper.read_bytes() == b"unknown helper"
    assert stack.provider.read_bytes() == stack.bundle[install.PROVIDER]


def test_bundled_remote_check_runs_against_exact_disposable_distribution(
    stack: NS,
) -> None:
    for name in ("music_assistant", "aioslimproto"):
        version = "2.10.16" if name == "music_assistant" else "3.2.3"
        meta = stack.root / f"{name}-{version}.dist-info"
        meta.mkdir()
        (meta / "METADATA").write_text(
            f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
        )
    test_prefix = f"import sys; sys.path.insert(0, {str(stack.root)!r})\n".encode()
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-", "check"],
        input=test_prefix + install.remote_program(None),
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert result.stderr == b""
    assert result.stdout.splitlines() == [
        b"MA 2.10.16, aioslimproto 3.2.3",
        b"C3 palette disk: volume-v2; changed=0; provider-changed=0",
    ]


def fixture_ssh(
    state: bytes,
    *,
    restart_code: int = 0,
    replaced: bool = False,
    restarted: bool = False,
):
    seen = []

    def fake(host: str, cmd: list[str], payload: bytes = b""):
        assert host == "fixture"
        seen.append((cmd, payload))
        if cmd[1] == "inspect":
            id_ = OTHER if replaced and len(seen) > 1 else ID
            started = "00:00:01" if restarted and len(seen) > 1 else "00:00:00"
            return subprocess.CompletedProcess(
                cmd,
                0,
                f"{id_} true 2026-01-01T{started}.123Z bind true\n".encode(),
                b"",
            )
        if cmd[1] == "exec":
            assert cmd[3] == ID and cmd[4:8] == [
                "/app/venv/bin/python",
                "-I",
                "-B",
                "-",
            ]
            assert payload
            return subprocess.CompletedProcess(cmd, 0, state, b"")
        assert cmd == ["docker", "restart", "--time", "10", ID]
        return subprocess.CompletedProcess(cmd, restart_code, (ID + "\n").encode(), b"")

    return seen, fake


@pytest.mark.parametrize(
    "changed,provider_changed,restarts", [(0, 0, False), (1, 0, False), (1, 1, True)]
)
def test_same_id_restart_only_after_real_provider_change(
    monkeypatch: pytest.MonkeyPatch, changed: int, provider_changed: int, restarts: bool
) -> None:
    status = f"C3 palette disk: volume-v2; changed={changed}; provider-changed={provider_changed}\n"
    seen, fake = fixture_ssh(status.encode())
    monkeypatch.setattr(connection, "ssh", fake)
    assert (
        install.container_action("rollback", "fixture", "test-addon", ID, None, True)
        == 0
    )
    expected = (
        ["inspect", "exec", "inspect", "restart"] if restarts else ["inspect", "exec"]
    )
    assert [cmd[1] for cmd, _ in seen] == expected


def test_pin_and_restart_failure_never_retry_or_touch_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = b"C3 palette disk: palette; changed=1; provider-changed=1\n"
    seen, fake = fixture_ssh(good, restart_code=1)
    monkeypatch.setattr(connection, "ssh", fake)
    for pin in (None, "0a", OTHER):
        with pytest.raises(ValueError):
            install.container_action("apply", "fixture", "test-addon", pin, None, True)
    assert [cmd[1] for cmd, _ in seen] == ["inspect"]
    seen.clear()
    assert (
        install.container_action("apply", "fixture", "test-addon", ID, None, True)
        == install.RESTART_UNCONFIRMED
    )
    assert [cmd[1] for cmd, _ in seen] == [
        "inspect",
        "exec",
        "inspect",
        "restart",
        "exec",
    ]
    assert seen[-1][0][-1] == "check"
    seen, fake = fixture_ssh(good, replaced=True)
    monkeypatch.setattr(connection, "ssh", fake)
    with pytest.raises(ValueError, match="replaced or restarted; no restart"):
        install.container_action("apply", "fixture", "test-addon", ID, None, True)
    assert [cmd[1] for cmd, _ in seen] == ["inspect", "exec", "inspect"]
    seen, fake = fixture_ssh(good, restarted=True)
    monkeypatch.setattr(connection, "ssh", fake)
    with pytest.raises(ValueError, match="replaced or restarted; no restart"):
        install.container_action("apply", "fixture", "test-addon", ID, None, True)
    assert [cmd[1] for cmd, _ in seen] == ["inspect", "exec", "inspect"]
