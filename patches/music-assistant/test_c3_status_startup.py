"""Execute the rendered provider lifecycle and existing mixer on exact parser TCP."""

from __future__ import annotations

import ast
import asyncio
import logging
import sys
from types import ModuleType
from types import SimpleNamespace as NS
from typing import cast
from urllib.parse import unquote

import c3_palette_lms
import c3_status_lms
import c3_status_stage as stage
import c3_volume as volume
import pytest
from test_c3_palette_lms import named, offline_cli, selected
from test_c3_status_lms import MAC, Event, fixture, snapshot

PACKAGE = "_c3_status_lifecycle"


def methods(provider):
    root = ast.parse(provider)
    cls = next(
        item
        for item in root.body
        if isinstance(item, ast.ClassDef) and item.name == "SqueezelitePlayerProvider"
    )
    return {
        f.name: f
        for f in cls.body
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


async def replay(ma_fixture, monkeypatch, tmp_path, flavor):
    f = fixture(ma_fixture)
    f.mass.loop = asyncio.get_running_loop()
    f.mass.storage_path = tmp_path
    f.mass.streams = NS(
        publish_ip="127.0.0.1",
        register_dynamic_route=lambda *_: None,
        unregister_dynamic_route=lambda *_: None,
    )
    local = tmp_path / c3_status_lms.PLAYER_FILE
    local.write_text(MAC + "\n")
    local.chmod(0o600)
    cli_data = (ma_fixture / volume.CLI).read_bytes()
    pristine = (ma_fixture / volume.SLIM).read_bytes()
    baseline = (
        volume.slim_candidate(pristine.decode()).encode()
        if flavor != "stock"
        else pristine
    )
    if flavor == "palette":
        import c3_palette_stage

        baseline = c3_palette_stage.render_provider(baseline)
        # Activate the existing palette hook in the synthetic workspace to
        # exercise both wrapper layers on the actual same TCP connection.
        pair = tmp_path / c3_palette_lms.PAIR_NAME
        pair.write_text(MAC.replace(":", "") + " " + bytes(range(32)).hex() + "\n")
        pair.chmod(0o600)
    candidate = stage.render_provider(baseline, cli_data)
    before, after = methods(baseline), methods(candidate)
    assert "configure_c3_status" not in ast.dump(after["handle_async_init"])
    assert "configure_c3_status" in ast.dump(after["loaded_in_mass"])
    assert "configure_c3_status" not in ast.dump(
        after.get("_handle_c3_mixer", ast.Pass())
    )
    if "_handle_c3_mixer" in before:
        assert ast.dump(before["_handle_c3_mixer"]) == ast.dump(
            after["_handle_c3_mixer"]
        )

    monkeypatch.setitem(sys.modules, PACKAGE, ModuleType(PACKAGE))
    monkeypatch.setitem(sys.modules, PACKAGE + ".c3_status_lms", c3_status_lms)
    monkeypatch.setitem(sys.modules, PACKAGE + ".c3_palette_lms", c3_palette_lms)
    mapper = ModuleType(PACKAGE + ".c3_art_palette")
    mapper.__dict__["PaletteRoute"] = lambda _: NS(
        clear=lambda: None, snapshot=lambda *_: None
    )
    monkeypatch.setitem(sys.modules, mapper.__name__, mapper)
    enums = ModuleType("music_assistant_models.enums")
    enums.__dict__["EventType"] = Event
    monkeypatch.setitem(sys.modules, "music_assistant_models.enums", enums)

    class ProviderBase:
        async def loaded_in_mass(self):
            pass

    class SlimServer:
        def __init__(self, *, cli_port, **kwargs):
            self.cli = offline_cli(cli_data)()
            self.cli.cli_port = cli_port
            self.cli.server = self
            self.socket = None

        def get_player(self, mac):
            return f.player.client if mac == MAC else None

        def subscribe(self, callback):
            self.callback = callback

        async def start(self):
            self.socket = await asyncio.start_server(
                self.cli._handle_cli_client, "127.0.0.1", 0
            )

        async def stop(self):
            assert self.socket is not None
            self.socket.close()
            await self.socket.wait_closed()

    async def vlan_free(_):
        return False

    async def native_volume(value):
        f.player.state.volume_level = value
        f.player.client.volume_level = value
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC)

    f.player.client.volume_level = f.player.state.volume_level
    f.player.client.volume_set = native_volume
    compiled = selected(
        candidate,
        [named("SqueezelitePlayerProvider")],
        {
            "__name__": PACKAGE + ".provider",
            "__package__": PACKAGE,
            "PlayerProvider": ProviderBase,
            "SqueezelitePlayer": type(f.player),
            "SlimServer": SlimServer,
            "cast": cast,
            "logging": logging,
            "C3_PLAYER_ID": MAC,
            "is_port_in_use": vlan_free,
            "VERBOSE_LOG_LEVEL": 5,
            "CONF_PORT": "native",
            "CONF_CLI_TELNET_PORT": "telnet",
            "CONF_CLI_JSON_PORT": "json",
        },
    )
    provider = compiled["SqueezelitePlayerProvider"]()
    provider.logger = logging.getLogger("rendered-startup-fixture")
    provider.mass = f.mass
    provider.config = NS(get_value={"native": 3483, "telnet": 9090, "json": 9000}.get)
    f.player.provider = provider
    await provider.handle_async_init()
    assert not hasattr(provider, "_c3_status_cli")
    await provider.loaded_in_mass()
    assert provider._c3_status_cli is not None
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", provider.slimproto.socket.sockets[0].getsockname()[1]
    )

    async def send(command):
        writer.write(command.encode("ascii") + b"\n")
        await writer.drain()

    async def read():
        return (await asyncio.wait_for(reader.readline(), timeout=0.8)).decode("ascii")

    try:
        await send(f"{MAC} c3listen1 ?")
        assert unquote(await read()).strip() == f"{MAC} c3listen1 ok"
        assert snapshot(await read())[1]["mixer volume"] == "52"
        await send(f"{MAC} mixer volume +2")
        assert unquote(await read()).strip() == f"{MAC} mixer volume +2"
        assert snapshot(await read())[1]["mixer volume"] == "54"
        await send(f"{MAC} c3status1 ?")
        assert unquote(await read()).strip() == f"{MAC} c3status1 ok"
        assert snapshot(await read())[0] == 2
        if flavor == "palette":
            # Palette wrapper still intercepts its command after status attaches.
            await send("c3pal1 a" + "0" * 64 + " ?")
            assert (await read()).strip().endswith(" x")
        await provider.unload()
        assert await read() == ""
    finally:
        writer.close()
        await writer.wait_closed()
        if provider.slimproto is not None:
            await provider.unload()


@pytest.mark.parametrize("flavor", ("stock", "volume", "palette"))
def test_rendered_provider_start_and_mixer(ma_fixture, monkeypatch, tmp_path, flavor):
    asyncio.run(replay(ma_fixture, monkeypatch, tmp_path, flavor))
