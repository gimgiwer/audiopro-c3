"""Use MA_FIXTURE for tests on the installed MA and aioslimproto source trees."""

import ast
import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

HERE = Path(__file__).parent
C3 = "02:22:6c:b8:85:ac"
RELATIVE = Path("music_assistant/providers/squeezelite/player.py")


@pytest.fixture
def player(tmp_path: Path) -> Path:
    if "MA_FIXTURE" not in os.environ:
        pytest.skip(
            "set MA_FIXTURE to a directory with MA 2.10.16 and aioslimproto 3.2.3"
        )
    fixture = Path(os.environ["MA_FIXTURE"])
    for package, version, path in (
        ("music_assistant", "2.10.16", RELATIVE),
        ("aioslimproto", "3.2.3", Path("aioslimproto/cli.py")),
    ):
        dist = tmp_path / f"{package}-{version}.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(f"Name: {package}\nVersion: {version}\n")
        target = tmp_path / path
        target.parent.mkdir(parents=True)
        target.write_bytes((fixture / path).read_bytes())
    return tmp_path / RELATIVE


def run(player: Path, action: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-", action],
        cwd=player.parents[3],
        input=(HERE / "c3_transport.py").read_text(),
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )


def test_dry_run_apply_and_undo(player: Path) -> None:
    initial = player.read_bytes()
    assert run(player, "--check").returncode == 1
    assert player.read_bytes() == initial
    assert list(player.parent.iterdir()) == [player]
    assert run(player, "--apply").returncode == 0
    changed = player.read_bytes()
    assert changed != initial
    assert run(player, "--check").returncode == 0
    assert run(player, "--apply").returncode == 0
    assert player.read_bytes() == changed
    assert run(player, "--rollback").returncode == 0
    assert player.read_bytes() == initial
    assert run(player, "--rollback").returncode == 0


def test_refuse_source_drift(player: Path) -> None:
    unknown = player.read_bytes() + b"# local changes\n"
    player.write_bytes(unknown)
    assert run(player, "--apply").returncode == 2
    assert run(player, "--rollback").returncode == 2
    assert player.read_bytes() == unknown


def test_refuse_changed_backup(player: Path) -> None:
    assert run(player, "--apply").returncode == 0
    installed = player.read_bytes()
    player.with_name("player.py.c3-backup").write_bytes(b"other")
    assert run(player, "--rollback").returncode == 2
    assert player.read_bytes() == installed


@pytest.mark.parametrize(
    ("button", "handler"),
    [
        ("play_pause", "cmd_play_pause"),
        ("play", "cmd_play"),
        ("pause", "cmd_pause"),
        ("fwd", "cmd_next_track"),
        ("rew", "cmd_previous_track"),
    ],
)
def test_button_without_queue(player: Path, button: str, handler: str) -> None:
    assert run(player, "--apply").returncode == 0
    # Compile only the installed callback, without loading MA's optional providers.
    method = next(
        node
        for node in ast.walk(ast.parse(player.read_bytes()))
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_handle_player_cli_event"
    )
    namespace: dict[str, object] = {"cast": cast, "SlimEvent": SimpleNamespace}
    # Reason: the installer pins the SHA-256 of this exact module before the test runs.
    exec(compile(ast.Module([method], []), str(player), "exec"), namespace)  # noqa: S102
    cli_event = cast(
        Callable[[SimpleNamespace, SimpleNamespace], Awaitable[None]],
        namespace["_handle_player_cli_event"],
    )
    players = Mock()
    command = AsyncMock()
    setattr(players, handler, command)
    queues = Mock()
    queues.get_active_queue.return_value = None
    speaker = SimpleNamespace(
        player_id=C3,
        mass=SimpleNamespace(players=players, player_queues=queues),
    )
    event = SimpleNamespace(data=f"button {button}")
    asyncio.run(cli_event(speaker, event))
    command.assert_awaited_once_with(C3)
    queues.get_active_queue.assert_not_called()
    speaker.player_id = "00:00:00:00:00:01"
    asyncio.run(cli_event(speaker, event))
    queues.get_active_queue.assert_called_once_with(speaker.player_id)
    command.assert_awaited_once_with(C3)


def test_refuse_new_release(player: Path) -> None:
    initial = player.read_bytes()
    metadata = player.parents[3] / "music_assistant-2.10.16.dist-info" / "METADATA"
    metadata.write_text("Name: music_assistant\nVersion: 2.11.0\n")
    assert run(player, "--apply").returncode == 2
    assert player.read_bytes() == initial


def test_refuse_cli_drift(player: Path) -> None:
    initial = player.read_bytes()
    (player.parents[3] / "aioslimproto/cli.py").write_text("# new CLI\n")
    assert run(player, "--apply").returncode == 2
    assert player.read_bytes() == initial


def test_preserve_file_mode(player: Path) -> None:
    player.chmod(0o640)
    assert run(player, "--apply").returncode == 0
    assert player.stat().st_mode & 0o777 == 0o640
    assert run(player, "--rollback").returncode == 0
    assert player.stat().st_mode & 0o777 == 0o640
