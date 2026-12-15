"""Replay actual LMS + MA callbacks with fake player/Spotify transports."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import logging
import urllib.parse
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Final

C3 = "02:00:00:00:00:57"
OTHER = "aa:bb:cc:dd:ee:ff"
SLIM = Path("music_assistant/providers/squeezelite/provider.py")
SPOTIFY = Path("music_assistant/providers/spotify_connect/provider.py")
CLI = Path("aioslimproto/cli.py")
CONTROLLER = Path("music_assistant/controllers/players/controller.py")

PlaybackState = NS(PLAYING="playing")
PlayerType = NS(GROUP="group")
PlayerLockPurpose = NS(VOLUME="volume")
ATTR_VOLUME_TARGET = "target"
ATTR_FAKE_MUTE = "fake_mute"
PLAYER_CONTROL_NATIVE = "native"
PLAYER_CONTROL_FAKE = "fake"
PLAYER_CONTROL_NONE = "none"
VOLUME_MODE_SYNC_SPOTIFY = "sync_spotify"
INITIAL_VOLUME_GRACE_S = 2
EventType = NS(PLAYER_CLI_EVENT="cli_event")
SlimCLICommand = NS
time = NS(time=lambda: 10.0, monotonic=lambda: 100.0)
logger = logging.getLogger("c3-volume-fixture")


class PluginProvider:
    pass


class SoloistBackend:
    def __init__(self) -> None:
        self.commands = []

    async def set_volume(self, value: int) -> None:
        self.commands.append(value)


def extract(path: Path, names: list[str], constants: tuple[str, ...] = ()) -> dict:
    tree = ast.parse(path.read_bytes())
    assigns = [
        node
        for node in tree.body
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id in constants
        )
        or (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in constants
        )
    ]
    methods = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in names
    ]
    for node in methods:
        node.decorator_list.clear()
    ns = {
        **globals(),
        "inspect": inspect,
        "suppress": contextlib.suppress,
        "Final": Final,
    }
    # Reason: exact fixture source, run real callbacks against fake subprocess/IO.
    exec(compile(ast.Module([*assigns, *methods], []), str(path), "exec"), ns)  # noqa: S102
    return {name: ns[name] for name in names}


def implementation(ma_fixture: Path, candidate: Path) -> tuple[type, type, type, type]:
    cli = extract(
        ma_fixture / CLI,
        [
            "parse_args",
            "parse_value",
            "_dispatch_command",
            "_handle_button",
            "_handle_cli_client",
            "_handle_mixer",
            "_publish_unhandled_command",
            "_format_cli_response",
        ],
    )
    slim = extract(candidate / SLIM, ["_handle_c3_mixer"], ("C3_PLAYER_ID",))
    spotify = extract(
        candidate / SPOTIFY,
        ["on_volume_change", "_handle_volume_event", "_push_volume_to_backend"],
        ("C3_PLAYER_ID", "C3_VOLUME_ECHO_TTL_S"),
    )
    ctl = extract(
        ma_fixture / CONTROLLER,
        [
            "cmd_volume_set",
            "_handle_cmd_volume_set",
            "_notify_source_volume_change",
            "_record_volume_target",
            "_volume_nudge_base",
        ],
    )
    return (
        type("CLI", (), cli),
        type("Slim", (), slim),
        type("Spotify", (PluginProvider,), spotify),
        type("Controller", (), ctl),
    )


async def exercise(ma_fixture: Path, candidate: Path) -> None:
    time.monotonic = lambda: 100.0
    cli_type, slim_type, provider_type, ctl_type = implementation(ma_fixture, candidate)
    controller, spotify, slim, cli = (
        ctl_type(),
        provider_type(),
        slim_type(),
        cli_type(),
    )
    backend = SoloistBackend()
    player_volumes: list[int] = []
    other_volumes: list[int] = []
    state = NS(volume_level=50)
    other = NS(volume_level=24, muted=False)
    player = NS(
        player_id=C3,
        type="single",
        state=state,
        extra_data={},
        volume_control=PLAYER_CONTROL_NATIVE,
    )
    device = NS(volume_level=50, muted=False)

    async def set_volume(value):
        player_volumes.append(value)
        state.volume_level = device.volume_level = value

    async def other_set_volume(value):
        other_volumes.append(value)
        other.volume_level = value

    async def mute(value):
        device.muted = value

    async def unused_callback(*_):
        raise AssertionError("Unexpected fallback event callback")

    device.volume_set = player.volume_set = set_volume
    device.mute = mute
    device.callback = unused_callback
    other.volume_set = other_set_volume
    controller.get_player = lambda player_id, *_: player if player_id == C3 else None
    controller._stays_silent_on_volume_change = lambda *_: False
    controller._invalidate_group_volume_snapshot = lambda *_: None
    controller._unexpired_volume_target = lambda p: p.extra_data.get(
        ATTR_VOLUME_TARGET, (None,)
    )[0]
    controller.get_player_lock = lambda *_: contextlib.nullcontext()
    controller.scale_volume_to_device = lambda _, value: value
    controller.get_audio_source_session = lambda _: NS(
        provider_instance_id="spotify_connect", source_id=C3
    )
    controller.mass = NS(get_provider=lambda _: spotify)
    spotify.logger = cli.logger = logger
    spotify.mass = slim.mass = NS(players=controller)
    spotify._resolve_volume_mode = lambda: VOLUME_MODE_SYNC_SPOTIFY
    daemon = NS(
        backend=backend,
        player_id=C3,
        in_use_by_player=C3,
        playing=True,
        spotify_session_active=True,
        last_volume_sent=50,
        last_session_active_time=0,
        c3_volume_echoes=deque(maxlen=16),
    )
    spotify._daemons = {C3: daemon}
    cli.server = NS(get_player=lambda mac: {C3: device, OTHER: other}.get(mac))
    cli.command_handler = slim._handle_c3_mixer

    async def lines(*requests: str) -> list[str]:
        reader = asyncio.StreamReader()
        reader.feed_data(("\n".join(requests) + "\n").encode())
        reader.feed_eof()

        class Writer:
            def __init__(self) -> None:
                self.replies: list[str] = []

            def write(self, payload: bytes) -> None:
                self.replies.append(urllib.parse.unquote(payload.decode().strip()))

            async def drain(self) -> None:
                pass

            def is_closing(self) -> bool:
                return True

        writer = Writer()
        await cli._handle_cli_client(reader, writer)
        return writer.replies

    answers = await lines(
        f"{C3} mixer volume +2",
        f"{C3} mixer volume +2",
        f"{C3} mixer volume ?",
        f"{C3} mixer muting toggle",
        f"{OTHER} mixer volume +2",
    )
    assert player_volumes == [52, 54] and device.volume_level == 54
    assert device.muted and other_volumes == [26]
    assert len(answers) == 5 and answers[2].endswith(" volume 54")
    assert backend.commands == [52, 54]  # red on unpatched LMS
    await spotify._handle_volume_event(daemon, 52)
    await spotify._handle_volume_event(daemon, 54)
    assert player_volumes == [52, 54] and device.volume_level == 54
    await spotify._handle_volume_event(daemon, 61)
    assert player_volumes == [52, 54, 61] and device.volume_level == 61
    assert backend.commands == [52, 54]
    await lines(
        f"{C3} mixer volume -3", f"{C3} mixer volume 99", f"{C3} mixer volume +2"
    )
    assert player_volumes[-3:] == [58, 99, 100]
    await lines(f"{C3} mixer volume 1", f"{C3} mixer volume -2")
    assert player_volumes[-2:] == [1, 0]
    time.monotonic = lambda: 101.0
    await spotify._handle_volume_event(daemon, 58)
    assert player_volumes[-1] == 58  # expired match is fresh input
    assert backend.commands[-1] == 0  # remote event did not loop back to Spotify


def test_c3_volume_end_to_end(ma_fixture: Path, volume_stage: Path) -> None:
    asyncio.run(exercise(ma_fixture, volume_stage / "candidate"))
