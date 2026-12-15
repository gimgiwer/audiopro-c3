"""Mock audio/Spotify/config; replay the real CLI and selected MA 2.10.16 methods."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import inspect
import json
import logging
import os
import subprocess
import sys
import urllib.parse
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS
from typing import cast

import c3_preset_candidate
import pytest

PLAYER_FILE = Path("music_assistant/providers/squeezelite/player.py")
MA = Path("music_assistant/controllers")
CLI_HASH = "7423d388054efee35191f9a815d9c5453a14536f4e5860e579d774ae3d988f8c"
QUEUE_HASH = "3cacfda1d4c4adaad74ed6f973643f140cdb17a4f7fd0047a06bca187c9bb1c3"
C3 = "02:00:00:00:00:42"
OTHER = "02:00:00:00:00:84"

MediaType = NS(PLAYLIST="playlist", RADIO="radio", AUDIO_SOURCE="source", TRACK="track")
QueueOption = NS(REPLACE="replace")
PlayerType = NS(GROUP="group")
PlayerLockPurpose = NS(PLAYBACK=NS(value="playback"))
PlaybackState = NS(PLAYING="playing", PAUSED="paused", IDLE="idle")
EventType = NS(PLAYER_CLI_EVENT="cli_event")
SlimCLICommand = NS
ATTR_PLAY_ACTION_IN_PROGRESS = "play_action"
VERBOSE_LOG_LEVEL = 5
suppress = contextlib.suppress
logger = logging.getLogger("c3-preset-proof")


class MusicAssistantError(Exception):
    pass


def methods(file: Path, *names: str) -> dict:
    tree = ast.parse(file.read_bytes())
    future = next(
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "__future__"
    )
    selected = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name in names
    ]
    assert len(selected) == len(names)
    for node in selected:
        node.decorator_list.clear()
    namespace = {**globals(), "cast": cast, "inspect": inspect, "functools": functools}
    exec(compile(ast.Module([future, *selected], []), str(file), "exec"), namespace)  # noqa: S102
    return {name: namespace[name] for name in names}


@pytest.fixture
def preset_files(ma_fixture: Path, tmp_path: Path) -> NS:
    upstream = (
        Path(os.environ.get("MA_QUEUE_FIXTURE") or ma_fixture) / MA / "player_queues"
    )
    source = (ma_fixture / PLAYER_FILE).read_bytes()
    transport = c3_preset_candidate.target_transport(source, C3)
    player = tmp_path / "candidate-player.py"
    player.write_bytes(c3_preset_candidate.candidate(source, transport, C3))
    cli = ma_fixture / "aioslimproto/cli.py"
    assert sha256(cli.read_bytes()).hexdigest() == CLI_HASH
    assert sha256((upstream / "controller.py").read_bytes()).hexdigest() == QUEUE_HASH
    return NS(
        cli=cli,
        player=player,
        queue_controller=upstream / "controller.py",
        queue_helpers=upstream / "helpers.py",
        player_controller=ma_fixture / MA / "players/controller.py",
    )


class Fixture:
    def __init__(self, files: NS) -> None:
        self.cli = type(
            "CLI",
            (),
            methods(
                files.cli,
                "parse_args",
                "parse_value",
                "_dispatch_command",
                "_handle_button",
                "_handle_cli_client",
                "_publish_unhandled_command",
                "_format_cli_response",
            ),
        )()
        player_cls = type(
            "Player",
            (),
            methods(
                files.player,
                "_handle_player_cli_event",
                "_play_c3_preset",
            ),
        )
        self.player = player_cls()
        self.player.player_id = C3
        self.player.state = NS(
            powered=False,
            playback_state=PlaybackState.IDLE,
            active_group=None,
            synced_to=None,
            group_members=(),
        )
        self.other = player_cls()
        self.other.player_id = OTHER
        self.other.state = NS()
        self.source = None
        self.resolution_hook = lambda: None
        self.actions = []
        self.pending = []
        self.played = []
        self.preset_uri = "library://playlist/blue"
        self.resolved_item = NS(media_type=MediaType.PLAYLIST, uri=self.preset_uri)

        locks = methods(
            files.player_controller, "get_player_lock", "get_group_and_player_lock"
        )
        locks = {
            name: contextlib.asynccontextmanager(func) for name, func in locks.items()
        }
        players = type("PlayerController", (), locks)()
        players.get_player = lambda player_id: self.player if player_id == C3 else None
        players._task_held_locks = {}
        players._player_command_locks = {}
        players.logger = self.player.logger = self.other.logger = self.cli.logger = (
            logger
        )
        players.get_audio_source_session = lambda _: self.source
        self.players = players

        async def select_source(*_):
            raise AssertionError(
                "This prototype must not select or release a live source"
            )

        players.select_source = select_source
        players.cmd_play_pause = select_source
        players.cmd_play = select_source
        players.cmd_pause = select_source
        players.cmd_next_track = select_source
        players.cmd_previous_track = select_source
        queues = type(
            "PlayerQueues",
            (),
            methods(
                files.queue_controller,
                "play_media",
                "_is_audio_source",
                "_resolve_audio_source_request",
                "get",
            ),
        )()
        queues.get_active_queue = lambda *_: (
            None
        )  # idle legacy path may have no active queue
        queues._check_player_permission = lambda _: (
            None
        )  # synthetic configured local player
        queues.signal_update = lambda *_: None
        queues.on_player_update = lambda *_: None
        queues._queue_data = {
            C3: NS(queue=NS(extra_attributes={}), play_action_refcount=0),
        }
        queue_action = methods(files.queue_helpers, "handle_play_action")[
            "handle_play_action"
        ]

        @queue_action
        async def playback_sink(queue_obj, queue_id, item, option, *args):
            # Real CLI, MA entry point and playback lock; no audio I/O in this stand-in.
            assert queue_obj._queue_data[queue_id].queue.extra_attributes["play_action"]
            assert self.players._task_held_locks[asyncio.current_task()] == {
                f"playback_{C3}"
            }
            self.actions.append(
                (self.player.state.powered, self.player.state.playback_state)
            )
            self.played.append((queue_id, item.uri, option))
            self.player.state.powered = True
            self.player.state.playback_state = PlaybackState.PLAYING

        queues._handle_play_media = playback_sink.__get__(queues)
        self.queues = queues

        async def resolve(uri):
            assert uri == self.preset_uri
            self.resolution_hook()
            if self.resolved_item is None:
                raise MusicAssistantError("source fixture unavailable")
            return self.resolved_item

        config = NS(
            get_raw_player_config_value=lambda player, key: (
                self.preset_uri if player == C3 and key == "preset_2" else None
            )
        )
        self.player.mass = self.other.mass = self.queues.mass = NS(
            players=players,
            player_queues=self.queues,
            config=config,
            music=NS(get_item_by_uri=resolve),
        )
        self.cli.command_handler = None

        def device(player):
            return NS(
                callback=lambda *args: self.pending.append(
                    asyncio.create_task(
                        player._handle_player_cli_event(NS(data=args[-1]))
                    )
                ),
                # Do not accidentally use aioslimproto's stock HTTP preset side path.
                presets=[],
            )

        devices = {C3: device(self.player), OTHER: device(self.other)}
        self.cli.server = NS(get_player=devices.get)

    async def press(self, subcommand="c3_preset_2", player=C3):
        await self.replay_line(f"{player} button {subcommand}\n".encode())

    async def replay_line(self, line: bytes):
        reader = asyncio.StreamReader()
        reader.feed_data(line)
        reader.feed_eof()
        replies = []

        async def drain():
            pass

        writer = NS(
            write=lambda data: replies.append(
                urllib.parse.unquote(data.decode()).strip()
            ),
            drain=drain,
            is_closing=lambda: True,
        )
        await self.cli._handle_cli_client(reader, writer)
        assert replies == [line.decode().strip()]
        async with asyncio.timeout(1):
            await asyncio.gather(*self.pending)
        self.pending.clear()


@pytest.mark.parametrize("starting", ("idle", "playing"))
def test_native_ma_playlist(starting: str, preset_files: NS) -> None:
    async def replay():
        f = Fixture(preset_files)
        f.player.state.playback_state = starting
        f.player.state.powered = starting != "idle"
        await f.press()  # deliberately only slot 2 exists
        assert f.played == [(C3, f.preset_uri, "replace")]
        assert f.actions == [(starting != "idle", starting)]

    asyncio.run(replay())


@pytest.mark.parametrize("spotify_state", ("playing", "paused"))
def test_spotify_session_is_not_interrupted(
    spotify_state: str, preset_files: NS
) -> None:
    async def replay():
        f = Fixture(preset_files)
        f.source = NS(provider_instance_id="spotify_connect")
        f.player.state.playback_state = spotify_state
        await f.press()
        assert (
            not f.played and f.source and f.player.state.playback_state == spotify_state
        )

    asyncio.run(replay())


@pytest.mark.parametrize(
    "case",
    (
        "group",
        "synced",
        "leader",
        "no_slot",
        "other",
        "hold",
        "trailing",
        "live_source",
        "unavailable",
        "missing_queue",
    ),
)
def test_fail_closed(case: str, preset_files: NS) -> None:
    async def replay():
        f = Fixture(preset_files)
        player = OTHER if case == "other" else C3
        button = {
            "no_slot": "c3_preset_1",
            "hold": "c3_preset_2_hold",
            "trailing": "c3_preset_2 extra",
        }.get(case, "c3_preset_2")
        if case == "group":
            f.player.state.active_group = "existing_group"
        if case == "synced":
            f.player.state.synced_to = OTHER
        if case == "leader":
            f.player.state.group_members = (C3, OTHER)
        if case == "live_source":
            f.resolved_item.media_type = MediaType.AUDIO_SOURCE
        if case == "unavailable":
            f.resolved_item = None
        if case == "missing_queue":
            f.queues._queue_data.clear()
        await f.press(button, player)
        assert not f.played

    asyncio.run(replay())


def test_spotify_claim_in_front_of_queued_press(preset_files: NS) -> None:
    async def replay():
        f = Fixture(preset_files)
        async with f.players.get_player_lock(C3):
            press = asyncio.create_task(f.press())
            await asyncio.sleep(0)
            f.source = NS(provider_instance_id="spotify_connect")
        await press
        assert not f.played

    asyncio.run(replay())


def test_spotify_claim_during_media_resolution(preset_files: NS) -> None:
    async def replay():
        f = Fixture(preset_files)
        f.resolution_hook = lambda: setattr(
            f, "source", NS(provider_instance_id="spotify_connect")
        )
        await f.press()
        assert not f.played and f.source

    asyncio.run(replay())


def test_radio_uses_queue_and_not_raw_http(preset_files: NS) -> None:
    async def replay():
        f = Fixture(preset_files)
        f.preset_uri = "library://radio/untitled"
        f.resolved_item.media_type = MediaType.RADIO
        f.resolved_item.uri = f.preset_uri
        await f.press()
        assert f.played == [(C3, f.preset_uri, "replace")]

    asyncio.run(replay())


@pytest.mark.parametrize("spotify_state", (None, "playing", "paused"))
def test_rust_uart_wire_to_native_ma_queue(
    spotify_state: str | None, preset_files: NS
) -> None:
    if not (fixture := os.getenv("C3_PRESET_WIRE")):
        pytest.skip("set C3_PRESET_WIRE to the isolated QEMU UART transcript")
    transcript = json.loads(Path(fixture).read_text())
    wire = transcript.pop("native")
    assert len(wire) == 1
    # Shell harness independently asserts frames for each physical action;
    # remove the positive transport cases before verifying no-op preset rows.
    for name in (
        "cold_before_preset",
        "expired_preset_toggle",
        "default_cold",
        "source_change_cold",
    ):
        assert transcript.pop(name) == [f"{C3} power 1", f"{C3} button play"]
    toggle_wire = transcript["recent_preset_toggle"][0]
    for name in (
        "recent_preset_toggle",
        "recent_second_toggle",
        "ordinary_paused_toggle",
    ):
        assert transcript.pop(name) == [f"{C3} button play_pause"]
    assert transcript.pop("preset_before_source_change") == wire
    assert set(transcript) == {
        "aux",
        "aux_play",
        "bluetooth",
        "bluetooth_play",
        "default",
        "hold",
        "not_owned",
        "other_slot",
        "unconfirmed_start",
        "unconfirmed_switch",
        "unresolved",
    }
    assert all(not lines for lines in transcript.values())

    async def replay():
        f = Fixture(preset_files)
        if spotify_state is not None:
            f.source = NS(provider_instance_id="spotify_connect")
            f.player.state.playback_state = spotify_state
        await f.replay_line(f"{wire[0]}\n".encode())
        expected = [(C3, f.preset_uri, "replace")] if spotify_state is None else []
        assert f.played == expected

        # Exact MA chooses the gesture from its current source/player state,
        # not the old Rust-side LMS mode used to produce this wire command.
        method = methods(preset_files.player_controller, "cmd_play_pause")
        f.players.cmd_play_pause = method["cmd_play_pause"].__get__(f.players)
        f.players._get_player_with_redirect = f.players.get_player
        commands = []

        async def pause(player_id):
            commands.append(("pause", player_id))

        async def play(player_id):
            commands.append(("play", player_id))

        f.players.cmd_pause = pause
        f.players.cmd_play = play
        await f.replay_line(f"{toggle_wire}\n".encode())
        assert commands == [("play" if spotify_state == "paused" else "pause", C3)]
        assert f.played == expected

    asyncio.run(replay())


@pytest.mark.parametrize(
    "target",
    (
        "",
        "not-a-mac",
        "00:00:00:00:00:00",
        "01:00:00:00:00:01",
        "ff:ff:ff:ff:ff:ff",
        "02:00:00:00:00:42\n",
        "02-00-00-00-00-42",
    ),
)
def test_invalid_target_is_rejected(target: str) -> None:
    with pytest.raises(ValueError, match="nonzero unicast MAC"):
        c3_preset_candidate.validated_target(target)


def test_target_is_required_and_guard_checks_exact_source(
    ma_fixture: Path, tmp_path: Path
) -> None:
    generator = Path(c3_preset_candidate.__file__).resolve()
    stock = ma_fixture / PLAYER_FILE
    source = stock.read_bytes()
    target_only = tmp_path / "transport-player.py"
    target_only.write_bytes(c3_preset_candidate.target_transport(source, C3))
    output = tmp_path / "candidate-player.py"

    def run(*options: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(generator),
                *options,
                str(stock),
                str(target_only),
                str(output),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    assert run().returncode == 2  # no default or fixture target on the CLI
    assert run("--player-mac", OTHER).returncode == 2
    assert not output.exists()
    assert run("--player-mac", C3).returncode == 0
    expected = c3_preset_candidate.candidate(source, target_only.read_bytes(), C3)
    assert output.read_bytes() == expected
    assert run("--player-mac", C3).returncode == 2  # refuse overwriting an artifact
    another_transport = c3_preset_candidate.target_transport(source, OTHER)
    assert c3_preset_candidate.candidate(source, another_transport, OTHER) != expected
    with pytest.raises(ValueError, match="pinned stock and target"):
        c3_preset_candidate.candidate(source, target_only.read_bytes() + b"# drift", C3)
    with pytest.raises(ValueError, match="unexpected stock MA 2.10.16"):
        c3_preset_candidate.candidate(source + b"# drift", target_only.read_bytes(), C3)
