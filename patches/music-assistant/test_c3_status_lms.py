"""Exact MA event and aioslimproto parser replays, in disposable loopback only."""

from __future__ import annotations

import asyncio
import enum
import inspect
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace as NS
from typing import cast
from urllib.parse import unquote

import c3_palette_install as palette
import c3_preset_install as preset_install
import c3_status_lms as lms
import c3_status_stage as stage
import c3_volume as volume
import pytest
from test_c3_palette_lms import named, offline_cli, selected

MAC = "02:00:00:00:00:42"
OTHER = "02:00:00:00:00:84"
LOGGER = logging.getLogger("c3-status-offline")


class Event(enum.StrEnum):
    PLAYER_UPDATED = "player_updated"
    PLAYER_ADDED = "player_added"
    PLAYER_REMOVED = "player_removed"


def test_select_is_explicit_and_private(tmp_path):
    with pytest.raises(FileNotFoundError):
        lms.selected(tmp_path)
    f = tmp_path / lms.PLAYER_FILE
    f.write_text(MAC + "\n")
    f.chmod(0o644)
    with pytest.raises(ValueError):
        lms.selected(tmp_path)
    f.chmod(0o600)
    assert lms.selected(tmp_path) == MAC
    f.unlink()
    f.symlink_to(tmp_path / "absent")
    with pytest.raises(OSError):
        lms.selected(tmp_path)


def test_exact_render_does_not_change_volume_or_palette(ma_fixture, tmp_path):
    pristine = (ma_fixture / volume.SLIM).read_bytes()
    cli = (ma_fixture / volume.CLI).read_bytes()
    v2 = volume.slim_candidate(pristine.decode()).encode()
    paired = palette.stage.render_provider(v2)
    assert volume.digest(paired) == palette.CANDIDATE[volume.SLIM]
    for blob in (pristine, v2, paired):
        candidate = stage.render_provider(blob, cli)
        assert (
            candidate.replace(stage.HOOK.encode(), b"").replace(
                stage.UNHOOK.encode(), b""
            )
            == blob
        )
        compile(candidate, "<fixture>", "exec")
    with pytest.raises(ValueError, match="provider"):
        stage.render_provider(paired + b"\n", cli)
    with pytest.raises(ValueError, match="CLI"):
        stage.render_provider(paired, cli + b"\n")
    assert not list(tmp_path.iterdir())


class Renderer:
    def __init__(self) -> None:
        self.player_id = MAC
        self.provider = None
        self.client = NS(connected=True, device_address="127.0.0.1", current_media=None)
        self.state = NS(
            available=True,
            enabled=True,
            type="player",
            powered=True,
            playback_state="paused",
            volume_level=52,
            synced_to=None,
            active_group=None,
            group_members=(),
            current_media=None,
        )
        self._resolved_palette = lambda _: None
        self.__dict__["__final_playback_state"] = ("paused", 0, 0)


def fixture(ma_fixture):
    """Some harness state is synthetic; parser and event bus/mapping are actual."""
    raw = (ma_fixture / volume.CLI).read_bytes()
    assert volume.digest(raw) == volume.STOCK[volume.CLI]
    cli = offline_cli(raw)()
    media_source = (
        Path(os.getenv("MA_PALETTE_FIXTURE") or ma_fixture) / "music_assistant"
    )
    if not (media_source / "models/player.py").is_file():
        media_source = ma_fixture / "art-palette-proof/upstream/music_assistant"
    pinned = {
        ma_fixture
        / "music_assistant/mass.py": "32bcfdf3adb3b0fd84c46a0a95b409593c48c8d7f110278a5039e304239cd869",
        media_source
        / "models/player.py": "c1131903b6df6646dedb73b2ac82444c658e237f2d04de14ae9c360209140e0e",
        media_source
        / "controllers/players/audio_sources.py": "f5b041927e1ae6f62d8957df149cbf7ec9d1f9c2f026f041cf461e15cb63bb8f",
    }
    for path, digest in pinned.items():
        assert volume.digest(path.read_bytes()) == digest, path
    methods = selected(
        (ma_fixture / "music_assistant/mass.py").read_bytes(),
        [named("subscribe"), named("signal_event")],
        {
            "inspect": inspect,
            "cast": cast,
            "TYPE_CHECKING": False,
            "EventType": Event,
            "MassEvent": NS,
            "LOGGER": LOGGER,
            "VERBOSE_LOG_LEVEL": 5,
        },
    )
    media_model = selected(
        (media_source / "models/player.py").read_bytes(),
        [named("__audio_source_media")],
        {
            "final": lambda f: f,
            "PlayerMedia": NS,
            "MediaType": NS(AUDIO_SOURCE="audio_source"),
        },
    )
    source_model = selected(
        (media_source / "controllers/players/audio_sources.py").read_bytes(),
        [named("update_source_metadata")],
        {"time": time},
    )
    mass = type("Mass", (), methods)()
    mass._subscribers = set()
    mass.closing = False
    mass.verify_event_loop_thread = lambda _: None
    player = Renderer()
    mass.players = NS(get_player=lambda mac: player if mac == MAC else None)
    cli.server = NS(get_player=lambda mac: player.client if mac == MAC else None)
    player.provider = NS(mass=mass, slimproto=cli.server)
    status = lms.StatusCLI(player.provider, Renderer, MAC, tuple(Event))
    called = []
    old_volume = preset_install.target_volume(
        volume.SLIM, (ma_fixture / volume.SLIM).read_bytes(), MAC
    )
    real_volume = selected(
        old_volume, [named("_handle_c3_mixer")], {"C3_PLAYER_ID": MAC}
    )["_handle_c3_mixer"]

    async def volume_set(mac, value):
        assert mac == MAC
        player.state.volume_level = value
        mass.signal_event(Event.PLAYER_UPDATED, MAC, data=NS(stale=True))

    mass.players._volume_nudge_base = lambda p: p.state.volume_level
    mass.players.cmd_volume_set = volume_set

    async def prior(command):
        called.append((command.player_id, command.command, *command.args))
        return await real_volume(player.provider, command)

    cli.command_handler = prior
    status.attach(cli)
    session = NS(
        source_id="fixture-source",
        provider_instance_id="fixture-provider",
        source=NS(image=None, name="fixture"),
        source_uri="fixture://same-source",
        player_id=MAC,
        playback_session_id="fixture-epoch",
        stream_metadata=None,
    )

    def publish_current(mac):
        player.state.current_media = media_model["__audio_source_media"](
            player, session
        )
        mass.signal_event(Event.PLAYER_UPDATED, mac, data=None)

    source = NS(
        _source_sessions={MAC: session},
        trigger_player_update=publish_current,
        logger=LOGGER,
    )

    def metadata(title, provider="fixture-provider"):
        incoming = NS(
            title=title,
            artist="Fixture Artist",
            album="Fixture Album",
            description=None,
            image_url=None,
            duration=120,
        )
        source_model["update_source_metadata"](
            source, MAC, "fixture-source", provider, incoming
        )

    return NS(
        cli=cli,
        mass=mass,
        player=player,
        status=status,
        metadata=metadata,
        called=called,
    )


def snapshot(line):
    raw = line.strip().split(" ")
    assert unquote(raw[0]) == MAC and raw[1] == "c3state1"
    fields = dict(unquote(tok).split(":", 1) for tok in raw[3:])
    assert tuple(fields) == lms.FIELDS
    return int(raw[2]), fields


async def roundtrip(f):
    f.mass.loop = asyncio.get_running_loop()
    server = await asyncio.start_server(f.cli._handle_cli_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    handles = []

    async def open_(ip="127.0.0.1"):
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", port, local_addr=(ip, 0)
        )
        handles.append(writer)

        async def send(line):
            writer.write((line + "\n").encode())
            await writer.drain()

        async def receive():
            return (await asyncio.wait_for(reader.readline(), timeout=0.8)).decode()

        async def silence():
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(reader.readline(), timeout=0.035)

        return send, receive, silence, writer

    try:
        send, receive, silence, _ = await open_()
        await send("listen 1")
        assert (await receive()).strip() == "listen 1"
        await silence()  # No native Telnet event bridge.
        await send(f"{OTHER} c3listen1 ?")
        assert unquote(await receive()).strip() == f"{OTHER} c3listen1 x"
        foreign, foreign_rx, _, _ = await open_("127.0.0.2")
        await foreign(f"{MAC} c3listen1 ?")
        assert unquote(await foreign_rx()).strip() == f"{MAC} c3listen1 x"
        assert await f.cli._handle_command((MAC, ["c3listen1", "?"])) == {
            "_c3listen1": "x"
        }
        await send(f"{MAC} c3listen1 ?")
        assert unquote(await receive()).strip() == f"{MAC} c3listen1 ok"
        seq, initial = snapshot(await receive())
        assert seq == 0 and initial["mixer volume"] == "52" and initial["title"] == ""
        await silence()
        assert len(f.mass._subscribers) == 1
        await send(f"{MAC} mixer volume +2")
        assert unquote(await receive()).strip() == f"{MAC} mixer volume +2"
        seq, cur = snapshot(await receive())
        assert seq == 1 and cur["mixer volume"] == "54"
        # Several event wakes can coalesce. A stale event payload cannot take us back.
        f.player.state.volume_level = 56
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC, data=NS(volume_level=52))
        f.player.state.volume_level = 61
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC, data=NS(volume_level=54))
        assert snapshot(await receive())[1]["mixer volume"] == "61"
        f.mass.signal_event(Event.PLAYER_UPDATED, OTHER, data=None)
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC, data=NS(volume_level=52))
        await silence()
        f.metadata("One", provider="wrong-provider")
        await silence()
        f.player.state.playback_state = "playing"
        f.metadata("Uno: a%b 東京")
        seq, one = snapshot(await receive())
        assert seq == 3 and one["title"] == "Uno: a%b 東京"
        f.metadata("Deux")
        seq, two = snapshot(await receive())
        assert (
            seq == 4
            and two["title"] == "Deux"
            and f.player.client.current_media is None
        )
        await send(f"{MAC} c3status1 ?")
        assert unquote(await receive()).strip() == f"{MAC} c3status1 ok"
        assert snapshot(await receive()) == (5, two)
        f.player.state.active_group = "foreign"
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC)
        seq, group = snapshot(await receive())
        assert seq == 6 and group["title"] == "" and group["mixer volume"] == "61"
        f.player.client.connected = False
        f.mass.signal_event(Event.PLAYER_REMOVED, MAC)
        seq, ended = snapshot(await receive())
        assert seq == 7 and ended["player_connected"] == "0"
        assert await receive() == ""
        assert not f.mass._subscribers
        f.player.client.connected = True
        send2, receive2, _, _ = await open_()
        await send2(f"{MAC} c3listen1 ?")
        assert unquote(await receive2()).strip() == f"{MAC} c3listen1 ok"
        assert snapshot(await receive2())[0] == 0
        f.status.close()
        assert await receive2() == ""
        assert not f.mass._subscribers
    finally:
        for h in handles:
            h.close()
            await h.wait_closed()
        server.close()
        await server.wait_closed()


def test_exact_parser_bus_command_and_live_source_replay(ma_fixture):
    asyncio.run(roundtrip(fixture(ma_fixture)))


def test_backpressure_closes_only_the_feed(ma_fixture):
    async def replay():
        f = fixture(ma_fixture)
        called = []
        tr = NS(
            get_write_buffer_size=lambda: lms.MAX_PENDING,
            abort=lambda: called.append("abort"),
        )
        wr = NS(
            is_closing=lambda: False,
            transport=tr,
            get_extra_info=lambda _: ("127.0.0.1", 12345),
        )
        task = asyncio.current_task()
        assert task is not None
        c = lms.Connection(
            cast("asyncio.StreamWriter", wr),
            task,
            player=f.player,
            unsubscribe=lambda: called.append("unsubscribe"),
        )
        f.status.active = c
        f.status._emit(c)
        assert called == ["unsubscribe", "abort"]
        assert f.status.active is None

    asyncio.run(replay())
