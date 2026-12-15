"""Pinned MA/provider + actual CLI TCP exchange, entirely on disposable loopback."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hmac
import inspect
import logging
import os
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from typing import cast

import c3_palette_lms as lms
import c3_palette_stage as stage
import c3_preset_candidate as preset
import c3_preset_install as preset_install
import c3_volume as volume
import pytest

TARGET = "02:00:00:00:00:42"
OTHER = "02:00:00:00:00:84"
RAW_TARGET = bytes.fromhex(TARGET.replace(":", ""))
KEY = bytes(range(32))  # Synthetic public test vector only.
COLORS = bytes.fromhex("030a0406787a8432400c")
CLEAR = b"\x01" + bytes(9)
CMD = "c3pal1"
PACKAGE = "_c3_palette_fixture"
FUTURE = ast.parse("from __future__ import annotations").body[0]
suppress = contextlib.suppress
logger = logging.getLogger("c3-palette-offline")


def wire_tag(phase, c, s=b"", payload=b"", key=KEY, player=RAW_TARGET):
    # Independent client transcript construction, not production tag helper.
    return hmac.digest(
        key,
        b"c3-palette-lms/v1\0" + phase.encode() + b"\0" + player + c + s + payload,
        "sha256",
    )


def test_cross_language_vectors() -> None:
    c, s = bytes(range(16)), bytes(range(16, 32))
    vectors = {
        "hello": "633002902e976be15f230fdeb47cfef328599f1d4eea8985d1d9b1042c0a53a9",
        "challenge": "f74b304b03d3824e71ff6ad596e8b55cdadee908a1601d3c407a5ad3d99b147b",
        "fetch": "0073513b208ea19d88d5770ef9832b3473c9cee8375a564ff074253b35a74514",
        "palette": "205080aaf81bdc215d05f8e6210f2c70a4b5b0e9481866971460bf71db9e4417",
    }
    for phase, expected in vectors.items():
        sn = b"" if phase == "hello" else s
        payload = COLORS if phase == "palette" else b""
        assert (
            lms._sign(KEY, RAW_TARGET, phase.encode(), c, sn, payload).hex() == expected
        )
        assert wire_tag(phase, c, sn, payload).hex() == expected


def make_key(tmp_path: Path) -> Path:
    path = tmp_path / "private_test_key"
    path.write_bytes(KEY)
    path.chmod(0o600)
    return path


def test_read_only_private_key_constraints(tmp_path: Path) -> None:
    path = make_key(tmp_path)
    assert lms._read_key(str(path)) == KEY
    path.chmod(0o400)
    assert lms._read_key(str(path)) == KEY
    path.chmod(0o644)
    with pytest.raises(ValueError):
        lms._read_key(str(path))
    path.chmod(0o600)
    symlink = path.with_name("link")
    symlink.symlink_to(path)
    with pytest.raises(OSError):
        lms._read_key(str(symlink))
    fifo = path.with_name("pipe")
    os.mkfifo(fifo, 0o600)
    with pytest.raises(ValueError):
        lms._read_key(str(fifo))
    with pytest.raises(ValueError):
        lms._read_key(path.name)
    for value in (b"", bytes(32), KEY + b"\n"):
        path.write_bytes(value)
        with pytest.raises(ValueError):
            lms._read_key(str(path))


def test_disabled_or_half_config_never_binds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(lms.KEY_FILE_ENV, raising=False)
    monkeypatch.delenv(lms.TARGET_ENV, raising=False)
    assert not lms.configure(None, None, type(None), lambda _: pytest.fail("installed"))
    path = make_key(tmp_path)
    monkeypatch.setenv(lms.KEY_FILE_ENV, str(path))
    assert not lms.configure(
        NS(logger=logger), None, type(None), lambda _: pytest.fail("installed")
    )
    assert "disabled" in caplog.text
    assert str(path) not in caplog.text
    assert KEY.hex() not in caplog.text


@pytest.fixture
def upstream() -> Path:
    if not (root := os.getenv("MA_LMS_FIXTURE")):
        pytest.skip(
            "set MA_LMS_FIXTURE to exact MA 2.10.16 and aioslimproto 3.2.3 sources"
        )
    return Path(root).resolve(strict=True)


@pytest.fixture
def files(upstream: Path, tmp_path: Path) -> NS:
    cli = upstream / volume.CLI
    assert volume.digest(cli.read_bytes()) == volume.STOCK[volume.CLI]
    slim = (upstream / volume.SLIM).read_bytes()
    assert volume.digest(slim) == volume.STOCK[volume.SLIM]
    player = upstream / volume.TRANSPORT
    transport = preset.target_transport(player.read_bytes(), TARGET)
    synthetic_v2 = preset_install.target_volume(volume.SLIM, slim, TARGET)

    fixture = tmp_path / "stepped"
    for path, content in ((volume.SLIM, synthetic_v2), (volume.CLI, cli.read_bytes())):
        output = fixture / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
    output = tmp_path / "candidate"
    assert set(stage.stage(fixture, output, upstream, TARGET)) == {
        volume.SLIM,
        stage.PKG / "c3_art_palette.py",
        stage.PKG / "c3_palette_lms.py",
    }
    return NS(
        cli=cli.read_bytes(),
        slim=slim,
        transport=transport,
        synthetic_v2=synthetic_v2,
        candidate=output,
        fixture=fixture,
    )


def test_stage_preserves_exact_nonpalette_provider(
    files: NS, upstream: Path, tmp_path: Path
) -> None:
    staged = (files.candidate / volume.SLIM).read_bytes()
    assert (files.candidate / stage.PKG / "c3_palette_lms.py").read_bytes() == Path(
        lms.__file__
    ).read_bytes()
    assert (
        staged.replace(stage.HOOK.encode(), b"").replace(b"import os\n", b"", 1)
        == files.synthetic_v2
    )
    assert staged.index(stage.AFTER_VOLUME.encode()) < staged.index(stage.HOOK.encode())
    assert stage.HOOK.encode() in stage.render_provider(files.slim)
    canonical = volume.slim_candidate(files.slim.decode()).encode()
    assert stage.HOOK.encode() in stage.render_provider(canonical)
    with pytest.raises(ValueError, match="unrecognized Squeezelite"):
        stage.render_provider(files.synthetic_v2 + b"\n", files.slim, TARGET)
    with pytest.raises(ValueError, match="unrecognized Squeezelite"):
        stage.render_provider(files.synthetic_v2, files.slim, OTHER)
    with pytest.raises(FileExistsError):
        stage.stage(files.fixture, files.candidate, upstream, TARGET)
    (files.fixture / volume.CLI).write_bytes(files.cli + b"\n")
    with pytest.raises(ValueError, match="unrecognized aioslimproto"):
        stage.stage(files.fixture, tmp_path / "refused", upstream, TARGET)
    assert not (tmp_path / "refused").exists()


def selected(source: bytes, predicates, namespace: dict) -> dict:
    tree = ast.parse(source)
    choices = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.stmt) and any(select(node) for select in predicates)
    ]
    assert len(choices) == len(predicates)
    exec(  # noqa: S102
        compile(ast.Module([FUTURE, *choices], []), "<pinned MA fixture>", "exec"),
        namespace,
    )
    return namespace


def named(name):
    return lambda node: getattr(node, "name", None) == name


def offline_cli(source) -> type:
    names = (
        "parse_value",
        "parse_args",
        "_handle_cli_client",
        "_dispatch_command",
        "_format_cli_response",
        "_handle_command",
        "_handle_button",
        "_handle_mixer",
        "_publish_unhandled_command",
        "dict_to_strings",
    )
    ns = selected(
        source,
        [named(n) for n in (*names, "SlimCLICommand")],
        {
            "__name__": __name__,
            "dataclass": dataclass,
            "contextlib": contextlib,
            "asyncio": asyncio,
            "suppress": suppress,
            "inspect": inspect,
            "urllib": urllib,
            "EventType": NS(PLAYER_CLI_EVENT="cli_event"),
        },
    )
    cls = type("CLI", (), {n: ns[n] for n in names if n.startswith("_")})
    cls._handle_jsonrpc_client = lambda _: None
    cls.command_handler = None
    cls.logger = logger
    return cls


class ProviderBase:
    async def loaded_in_mass(self) -> None:
        pass


async def roundtrip(files: NS, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cli_class = offline_cli(files.cli)
    private_file = make_key(tmp_path)
    runtime_now = NS(value=100.0)
    original_palette_cli = lms.PaletteCLI

    def timed_palette_cli(key, player, snapshot):
        return original_palette_cli(
            key, player, snapshot, clock=lambda: runtime_now.value
        )

    monkeypatch.setattr(lms, "PaletteCLI", timed_palette_cli)
    monkeypatch.setenv(lms.KEY_FILE_ENV, str(private_file))
    monkeypatch.setenv(lms.TARGET_ENV, TARGET)
    monkeypatch.setitem(sys.modules, PACKAGE, ModuleType(PACKAGE))
    mapper_module = ModuleType(PACKAGE + ".c3_art_palette")
    monkeypatch.setitem(sys.modules, mapper_module.__name__, mapper_module)
    monkeypatch.setitem(sys.modules, PACKAGE + ".c3_palette_lms", lms)
    mapper = (files.candidate / stage.PKG / "c3_art_palette.py").read_bytes()
    exec(compile(mapper, "<pure mapper>", "exec"), mapper_module.__dict__)  # noqa: S102

    calls: list[tuple] = []
    read_model: list[str] = []
    pending = []

    class SlimServer:
        def __init__(self, **options) -> None:
            self.cli = cli_class()
            self.cli.server = self
            self.options = options
            self.players = {}

        def get_player(self, player_id):
            return self.players.get(player_id)

        def subscribe(self, callback) -> None:
            self.callback = callback

        async def start(self) -> None:
            self.socket = await asyncio.start_server(
                self.cli._handle_cli_client, "127.0.0.1", 0
            )

    class Renderer:
        player_id: str
        connected: bool
        client: Renderer
        state: NS
        logger: logging.Logger
        mass: NS
        provider: ProviderBase

        async def volume_set(self, volume_level: int) -> None:
            calls.append(("stock volume", volume_level))
            self.volume_level = volume_level

        def callback(self, player, event_type, data) -> None:
            assert player is self and event_type == "cli_event"
            pending.append(NS(data=data))

    def level(player_id, value):
        assert player_id == TARGET
        calls.append(("controlled volume", value))
        speaker.volume_level = value

    async def cmd_volume_set(player_id, value):
        level(player_id, value)

    async def cmd_play_pause(player_id):
        calls.append(("play_pause", player_id))

    speaker = Renderer()
    speaker.player_id = TARGET
    speaker.connected = True
    speaker.volume_level = 25
    speaker.client = speaker
    speaker.state = NS(
        available=True,
        playback_state="playing",
        synced_to=None,
        active_group=None,
        type="player",
        group_members=(),
        current_media=NS(
            source_id=TARGET,
            media_type="audio_source",
            queue_session_id="synthetic-session",
            image_url="https://i.scdn.co/image/" + "a" * 40,
            palette=NS(
                primary=(196, 74, 118),
                background_dark=(61, 9, 17),
                on_dark=(245, 200, 190),
            ),
        ),
    )
    session = NS(
        player_id=TARGET,
        playback_session_id="synthetic-session",
        stream_session_id="active",
        stream_metadata_reported=True,
        stream_metadata=NS(
            uri="spotify:track:" + "a" * 22,
            image_url=speaker.state.current_media.image_url,
        ),
    )

    def get_player(player_id):
        read_model.append(player_id)
        return speaker if player_id == TARGET else None

    async def is_port_in_use(_):
        return False

    speaker.logger = logger
    speaker.mass = NS(
        closing=False,
        streams=NS(publish_ip="127.0.0.1", register_dynamic_route=lambda *_: None),
        players=NS(
            get_player=get_player,
            get_audio_source_session=lambda _: session,
            _volume_nudge_base=lambda p: p.volume_level,
            cmd_volume_set=cmd_volume_set,
            cmd_play_pause=cmd_play_pause,
            cmd_play=None,
            cmd_pause=None,
            cmd_next_track=None,
            cmd_previous_track=None,
        ),
        player_queues=NS(),
    )
    provider_ns = selected(
        (files.candidate / volume.SLIM).read_bytes(),
        [
            named("SqueezelitePlayerProvider"),
            lambda node: (
                isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "C3_PLAYER_ID"
            ),
        ],
        {
            "__name__": PACKAGE + ".provider",
            "__package__": PACKAGE,
            "PlayerProvider": ProviderBase,
            "SqueezelitePlayer": Renderer,
            "SlimServer": SlimServer,
            "cast": cast,
            "logging": logging,
            "os": os,
            "is_port_in_use": is_port_in_use,
            "VERBOSE_LOG_LEVEL": 5,
            "CONF_PORT": "main",
            "CONF_CLI_TELNET_PORT": "telnet",
            "CONF_CLI_JSON_PORT": "json",
        },
    )
    transport_methods = selected(
        files.transport, [named("_handle_player_cli_event")], {"cast": cast}
    )
    provider_cls = provider_ns["SqueezelitePlayerProvider"]
    provider = provider_cls()
    provider.logger = logger
    provider.mass = speaker.mass
    provider.config = NS(get_value={"main": 3483, "telnet": 9090, "json": 9000}.get)
    with monkeypatch.context() as disabled_env:
        disabled_env.delenv(lms.KEY_FILE_ENV)
        await provider.handle_async_init()
        assert provider.slimproto.cli.command_handler == provider._handle_c3_mixer
    speaker.provider = provider
    await (
        provider.handle_async_init()
    )  # Rendered hook and actual v2 callback assignment.
    slim = provider.slimproto
    slim.players[TARGET] = speaker
    cli = slim.cli
    await (
        provider.loaded_in_mass()
    )  # Actual ordering; stub SlimServer only binds localhost.
    writers = []

    async def connect():
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", slim.socket.sockets[0].getsockname()[1]
        )
        writers.append(writer)

        async def query(line):
            writer.write(line.encode("ascii") + b"\n")
            await writer.drain()
            return (
                (await asyncio.wait_for(reader.readline(), timeout=1.0))
                .decode("ascii")
                .rstrip("\n")
            )

        return query, writer

    def make_hello(c, key=KEY, player=RAW_TARGET):
        return "h" + (c + wire_tag("hello", c, key=key, player=player)).hex()

    def command(token):
        return f"{CMD} {token} ?"

    def validate_token(line, echo, prefix, length):
        fields = line.split(" ")
        assert len(fields) == 3 and fields[:2] == [CMD, echo]
        token = fields[2]
        assert token.startswith(prefix) and len(token) == 1 + length * 2
        return bytes.fromhex(token[1:])

    async def negotiate(query, c):
        hello = make_hello(c)
        reply = await query(command(hello))
        data = validate_token(reply, hello, "s", 48)
        s, tag = data[:16], data[16:]
        assert any(s) and hmac.compare_digest(wire_tag("challenge", c, s), tag)
        return s, "a" + wire_tag("fetch", c, s).hex()

    async def read_palette(query, c, s, token):
        replied = validate_token(await query(command(token)), token, "p", 42)
        payload, tag = replied[:10], replied[10:]
        assert hmac.compare_digest(wire_tag("palette", c, s, payload), tag)
        return payload

    def denied(reply):
        fields = reply.split(" ")
        assert fields[fields.index(CMD) + 2] == "x"

    try:
        query, old_writer = await connect()
        other, _ = await connect()
        c = b"\x11" * 16  # decimal-looking hex demonstrates opaque prefixed parsing.
        valid = make_hello(c)
        for malformed in (
            command(make_hello(bytes(16))),
            command(make_hello(c, key=b"?" * 32)),
            command(make_hello(c, player=bytes.fromhex(OTHER.replace(":", "")))),
            command("h" + valid[1:].upper()),
            command("a" + "fe" * 32),
            f"{TARGET} {command(valid)}",
            command(valid) + " mode:play",
        ):
            denied(await query(malformed))
        s, token = await negotiate(query, c)
        denied(
            await query(command(valid))
        )  # Never replaces a pending challenge inside rate gate.
        denied(await other(command(token)))
        assert await cli._handle_command(("", [CMD, token, "?"])) == {"_c3pal1": "x"}
        for _ in range(24):
            denied(await query(command("a" + "fe" * 32)))
        assert not read_model and not pending and not calls
        active = await read_palette(query, c, s, token)
        assert active[0] == 3 and 0 < max(active[1:]) <= 176
        denied(await query(command(token)))
        assert read_model == [TARGET, TARGET] and not pending and not calls
        different_s, different_token = await negotiate(other, c)
        assert different_s != s
        denied(await other(command(token)))
        # Missed/new Spotify track metadata: signed clear, never previous colors.
        session.stream_metadata.uri = "spotify:track:" + "b" * 22
        session.stream_metadata.image_url = None
        assert await read_palette(other, c, different_s, different_token) == CLEAR
        assert not pending and not calls

        volume_reply = await query(f"{TARGET} mixer volume +2")
        assert urllib.parse.unquote(volume_reply) == f"{TARGET} mixer volume +2"
        assert (
            urllib.parse.unquote(await query(f"{TARGET} mixer volume ?"))
            == f"{TARGET} mixer volume 27"
        )
        await query(f"{TARGET} button play_pause")
        assert len(pending) == 1 and pending[0].data == "button play_pause"
        await transport_methods["_handle_player_cli_event"](speaker, pending.pop())
        assert calls == [("controlled volume", 27), ("play_pause", TARGET)]

        runtime_now.value += 1
        newer_c = b"\x27" * 16
        _, expiring_token = await negotiate(query, newer_c)
        runtime_now.value += 2
        denied(await query(command(expiring_token)))
        _, prior_token = await negotiate(query, newer_c)
        old_writer.close()
        await old_writer.wait_closed()
        reconnected, _ = await connect()
        rs, rt = await negotiate(reconnected, newer_c)
        denied(await reconnected(command(prior_token)))
        speaker.client.connected = False
        assert await read_palette(reconnected, newer_c, rs, rt) == CLEAR
        assert not pending and len(calls) == 2
    finally:
        for writer in writers:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
        slim.socket.close()
        await slim.socket.wait_closed()


def test_exact_provider_cli_and_transport(
    files: NS, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asyncio.run(roundtrip(files, monkeypatch, tmp_path))
