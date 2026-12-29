"""Replay MA 2.11.2 volume callbacks with fake network and audio transports."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import logging
import os
import subprocess
from collections import deque
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS
from typing import cast

import pytest

HERE = Path(__file__).parent
C3 = "02:00:00:00:00:57"
SLIM = Path("music_assistant/providers/squeezelite/provider.py")
SPOTIFY = Path("music_assistant/providers/spotify_connect/provider.py")
BACKEND = Path("music_assistant/providers/spotify_connect/soloist/backend.py")
PULSE_CAPTURE = Path("music_assistant/helpers/pulse_capture.py")
VOLUME = Path("music_assistant/controllers/players/volume.py")
INPUTS = {
    VOLUME: "120d164fa4ad59c485e8f3524d0c72a78ef1efda92c941e7984239300324075f",
    SLIM: "ec77e316c89720a4039fea885c9a9a9eb2ce95db45c3056b50be8b4107fc5720",
    SPOTIFY: "0c214984d7a5d9d48da461b50b3387406b1620115243e5d0c65519f3ced4145d",
    BACKEND: "82e44a92b616922c3f2974fe70fbf3800490e404b6952fc2b0c42938160ce15a",
    PULSE_CAPTURE: "d0e5c02e3406ff2b2d988231429f80a1833302ecbd36ef9f05f090740ef83591",
}


def methods(source: Path, names: list[str], namespace: dict) -> dict:
    tree = ast.parse(source.read_bytes())
    found = [
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name in names
    ]
    for node in found:
        node.decorator_list.clear()
    # Reason: run package callbacks against fake device and network boundaries.
    exec(compile(ast.Module(found, []), str(source), "exec"), namespace)  # noqa: S102
    return {name: namespace[name] for name in names}


@pytest.fixture
def sources(tmp_path: Path) -> tuple[Path, Path]:
    if not (fixture := os.getenv("MA_2112_FIXTURE")):
        pytest.skip("set MA_2112_FIXTURE to Music Assistant 2.11.2 package source")
    source = Path(fixture).resolve(strict=True)
    for relative, digest in INPUTS.items():
        blob = (source / relative).read_bytes()
        assert sha256(blob).hexdigest() == digest, relative
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(blob)
    subprocess.run(
        [
            "patch",
            "--batch",
            "-p1",
            "-d",
            str(tmp_path),
            "-i",
            str(HERE / "c3_volume_2_11_2.patch"),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )
    for relative in INPUTS:
        compile((tmp_path / relative).read_bytes(), str(relative), "exec")
    return source, tmp_path


def test_only_direct_c3_gets_the_soloist_latency_override(sources: tuple[Path, Path]):
    _, patched = sources
    child_env = methods(
        patched / PULSE_CAPTURE,
        ["child_env"],
        {"get_subprocess_env": lambda extra: extra},
    )["child_env"]
    server = NS(server_address="unix:/tmp/capture-test")
    for sink, expected in (
        ("spotify_connect_02_00_00_00_00_57_abcd1234", "900"),
        ("spotify_connect_02_00_00_00_00_58_abcd1234", None),
        ("spotify_connect_syncgroup_02_00_00_00_00_57_abcd1234", None),
        ("other_capture_02_00_00_00_00_57_abcd1234", None),
    ):
        assert child_env(server, sink).get("PULSE_LATENCY_MSEC") == expected


def rig(stock: Path, source: Path, player_id: str = C3) -> NS:
    clock = NS(value=100.0)
    namespace = {
        "cast": cast,
        "SqueezelitePlayer": object,
        "VOLUME_MODE_SYNC_SPOTIFY": "sync_spotify",
        "INITIAL_VOLUME_GRACE_S": 3,
        "BackendEventType": NS(VOLUME="volume"),
        "PlayerType": NS(GROUP="group"),
        "PlayerLockPurpose": NS(VOLUME="volume"),
        "PlayerFeature": NS(VOLUME_SET="volume_set"),
        "PLAYER_CONTROL_NATIVE": "native",
        "ATTR_FAKE_MUTE": "fake_mute",
        "time": NS(time=lambda: clock.value, monotonic=lambda: clock.value),
        "suppress": contextlib.suppress,
    }
    backend_class = type(
        "SoloistBackend",
        (),
        methods(
            source / BACKEND,
            ["set_volume", "_handle_volume_changed"],
            namespace,
        ),
    )
    namespace["SoloistBackend"] = backend_class
    backend = backend_class()
    spotify = type(
        "Spotify",
        (),
        methods(
            source / SPOTIFY,
            [
                "on_volume_change",
                "_push_volume_to_backend",
                "_handle_volume_event",
                "_handle_connection_lost",
                "_drop_stopped_claim",
                "_release_stream_claim",
            ],
            namespace,
        ),
    )()
    controller = type(
        "Controller",
        (),
        methods(
            stock / VOLUME,
            [
                "cmd_volume_set",
                "_handle_cmd_volume_set",
                "_volume_nudge_base",
            ],
            namespace,
        ),
    )()
    slim = type(
        "Slim", (), methods(source / SLIM, ["_handle_cli_command"], namespace)
    )()
    calls = NS(device=[], spotify=[], sink=[])
    player = NS(
        player_id=player_id,
        type="player",
        volume_level=25,
        extra_data={},
        volume_control="native",
        release_held_volume=lambda *_: None,
    )

    async def device_volume(level):
        calls.device.append(level)
        player.volume_level = level

    async def client_volume(level):
        calls.spotify.append(level)

    async def sink_volume(gain):
        calls.sink.append(gain)

    player.own_protocol = NS(volume_set=device_volume)
    player_lock = asyncio.Lock()
    controller.get_player = lambda *_: player
    controller._get_reachable_player = lambda *_: player
    controller._record_volume_target = lambda p, v: p.extra_data.update(target=v)
    controller._unexpired_volume_target = lambda p: p.extra_data.get("target")
    controller._invalidate_group_volume_snapshot = lambda *_: None
    controller.get_player_lock = lambda *_: player_lock
    controller._stays_silent_on_volume_change = lambda *_: False
    controller.scale_volume_to_device = lambda _, value: value

    async def source_volume(p, level):
        await spotify.on_volume_change(p.player_id, level)

    controller._notify_source_volume_change = source_volume
    slim.get_protocol = lambda _: NS(
        player=player, take_reported_volume=lambda *_: False
    )
    slim.mass = spotify.mass = NS(players=controller)
    spotify._resolve_volume_mode = lambda: "sync_spotify"
    spotify.logger = logging.getLogger("c3-volume-2112")
    daemon = NS(
        player_id=player_id,
        active_player_id=player_id,
        in_use_by_player=player_id,
        backend=backend,
        playing=True,
        spotify_session_active=True,
        last_volume_sent=25,
        last_session_active_time=0,
        c3_volume_echoes=deque(maxlen=16),
        c3_volume_confirmed=False,
    )
    spotify._daemons = {player_id: daemon}
    backend._sink_prefix = "spotify_connect_" + player_id.replace(":", "_")
    backend._volume_mode = "sync_spotify"
    backend._volume_lock = asyncio.Lock()
    backend._c3_volume_sync = player_id == C3
    backend._c3_volume_generation = 0
    backend._client = NS(set_volume=client_volume)
    backend._sink = NS(set_volume=sink_volume)
    backend._make_event = lambda _, **kw: NS(**kw)

    async def event_callback(event):
        await spotify._handle_volume_event(daemon, event.volume)

    backend._event_callback = event_callback
    return NS(
        backend=backend,
        spotify=spotify,
        controller=controller,
        slim=slim,
        calls=calls,
        player=player,
        daemon=daemon,
        clock=clock,
    )


async def panel(state: NS, level: int | str, player_id: str = C3) -> None:
    await state.slim._handle_cli_command(
        NS(
            player_id=player_id,
            command="mixer",
            args=["volume", level],
            kwargs={},
            sender_address="192.0.2.3",
        )
    )


def test_panel_volume_reaches_spotify_and_native_player(sources):
    stock, candidate = sources

    async def exercise():
        state = rig(stock, candidate)
        for level in (30, "+5", -5, 120, -120):
            await panel(state, level)
        assert state.calls.device == [30, 35, 30, 100, 0]
        assert state.calls.spotify == state.calls.device
        with pytest.raises(NotImplementedError):
            await panel(state, "?")
        with pytest.raises(NotImplementedError):
            await panel(state, 30, "other-player")
        with pytest.raises(NotImplementedError):
            await panel(rig(stock, stock), 30)

    asyncio.run(exercise())


def test_phone_can_lower_confirmed_direct_volume_during_connect(sources):
    stock, candidate = sources

    async def exercise(player_id):
        state = rig(stock, candidate, player_id)
        state.daemon.last_session_active_time = state.clock.value
        state.daemon.in_use_by_player = None
        await state.spotify._push_volume_to_backend(state.daemon, 25)
        await state.backend._handle_volume_changed(100)
        await state.backend._handle_volume_changed(16)
        await state.backend._handle_volume_changed(25)
        await state.backend._handle_volume_changed(100)
        assert state.calls.device == []
        state.daemon.in_use_by_player = player_id
        await state.backend._handle_volume_changed(15)
        await state.backend._handle_volume_changed(0)
        await state.backend._handle_volume_changed(100)
        assert state.player.volume_level == (0 if player_id == C3 else 25)
        state.clock.value += 3.1
        await state.backend._handle_volume_changed(19)
        return state.calls

    direct = asyncio.run(exercise(C3))
    assert direct.device == [15, 0, 19]
    assert direct.spotify == [25]
    assert asyncio.run(exercise("aa:bb:cc:dd:ee:ff")).device == [19]


def test_direct_volume_ignores_reports_after_session_loss(sources):
    stock, candidate = sources

    async def exercise():
        state = rig(stock, candidate)
        state.daemon.spotify_session_active = False
        # A stopped backend can leave its stream claim until MA tears it down.
        await state.backend._handle_volume_changed(100)
        assert state.player.volume_level == 25
        assert state.calls.device == []

    asyncio.run(exercise())


def test_soloist_exit_releases_the_old_direct_stream_on_resume(sources):
    stock, candidate = sources

    async def exercise(player_id):
        state = rig(stock, candidate, player_id)
        provider, daemon = state.spotify, state.daemon
        daemon.active_session_id = "old-stream"
        daemon.stopped_session_id = None
        provider._set_play_state = lambda d, *, playing: setattr(d, "playing", playing)

        def schedule_stop(d, player, *, paused):
            assert player == player_id and paused
            d.stopped_session_id = d.active_session_id

        provider._schedule_pause_stop = schedule_stop

        async def deactivate():
            pytest.fail("the old stream must not deactivate the new session")

        daemon.backend.deactivate = deactivate
        provider._handle_connection_lost(daemon)
        assert not daemon.spotify_session_active and not daemon.playing
        daemon.playing = daemon.spotify_session_active = True
        provider._drop_stopped_claim(daemon)
        if player_id == C3:
            assert daemon.in_use_by_player is None
            await provider._release_stream_claim(daemon, player_id, "old-stream")
        else:
            assert daemon.in_use_by_player == player_id

    asyncio.run(exercise(C3))
    asyncio.run(exercise("aa:bb:cc:dd:ee:ff"))


def test_concurrent_phone_then_panel_keeps_newer_panel_volume(sources):
    stock, candidate = sources

    async def exercise(source):
        state = rig(stock, source)
        sink_started, release_sink, panel_sent = (asyncio.Event() for _ in range(3))
        source_volume = state.controller._notify_source_volume_change

        async def sink_volume(gain):
            sink_started.set()
            await release_sink.wait()

        async def notify(player, level):
            panel_sent.set()
            await source_volume(player, level)

        state.backend._sink.set_volume = sink_volume
        state.controller._notify_source_volume_change = notify
        async with asyncio.timeout(0.3):
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(state.backend._handle_volume_changed(61))
                await sink_started.wait()
                tasks.create_task(state.controller.cmd_volume_set(C3, 52))
                await panel_sent.wait()
                release_sink.set()
        assert state.calls.device == [52]
        assert state.calls.spotify == [52]
        await state.backend._handle_volume_changed(63)
        assert state.calls.device == [52, 63]
        assert state.player.volume_level == 63

    with pytest.raises(TimeoutError):
        asyncio.run(exercise(stock))
    asyncio.run(exercise(candidate))


def test_older_panel_echo_cannot_undo_newer_volume(sources):
    stock, candidate = sources

    async def exercise(source, player_id=C3):
        state = rig(stock, source, player_id)
        await state.controller.cmd_volume_set(player_id, 30)
        await state.controller.cmd_volume_set(player_id, 35)
        await state.backend._handle_volume_changed(30)
        return state

    state = asyncio.run(exercise(candidate))
    assert state.calls.device == [30, 35]
    assert state.player.volume_level == 35
    baseline = asyncio.run(exercise(stock))
    assert baseline.player.volume_level == 30
    other = asyncio.run(exercise(candidate, "aa:bb:cc:dd:ee:ff"))
    assert other.player.volume_level == 30

    async def expired_echo():
        state.clock.value += 0.5
        await state.backend._handle_volume_changed(30)
        assert state.player.volume_level == 30

    asyncio.run(expired_echo())


def test_speaker_debounce_and_session_cancellation(sources):
    _, patched = sources

    async def probe(player_id, age, *, disconnected=False, group=None):
        calls = []

        async def delay(duration):
            calls.append(duration)
            if disconnected:
                daemon.spotify_session_active = False

        async def request(player, uri):
            calls.append((player, uri))

        provider = NS(
            mass=NS(
                players=NS(resolve_player_id=lambda x: x),
                player_queues=NS(play_media=request),
            ),
            logger=logging.getLogger("c3-test"),
        )
        daemon = NS(
            player_id=player_id,
            active_player_id=group,
            last_session_active_time=100 - age,
            spotify_session_active=True,
            playing=True,
            buffering=False,
            in_use_by_player=None,
            publish_name="test speaker",
            audio_source=NS(uri="test-source"),
        )
        fire = methods(
            patched / SPOTIFY,
            ["_deferred_play_media_fire"],
            {
                "asyncio": NS(sleep=delay, CancelledError=asyncio.CancelledError),
                "time": NS(time=lambda: 100.0),
                "PLAY_MEDIA_DEBOUNCE_S": 0.5,
            },
        )["_deferred_play_media_fire"]
        await fire(provider, daemon)
        return calls

    assert asyncio.run(probe(C3, 10)) == [0.15, (C3, "test-source")]
    assert asyncio.run(probe(C3, 0.1)) == [0.5, (C3, "test-source")]
    assert asyncio.run(probe(C3, 10, disconnected=True)) == [0.15]
    assert asyncio.run(probe(C3, 10, group="group")) == [0.5, ("group", "test-source")]
    assert asyncio.run(probe("other", 10)) == [0.5, ("other", "test-source")]
