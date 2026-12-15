"""Replay a native SQLite palette hit after restart through the actual LMS parser."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import threading
import time
from collections import OrderedDict
from io import BytesIO
from types import SimpleNamespace as NS
from typing import cast
from urllib.parse import unquote

import aiohttp
import c3_palette_lms
import c3_palette_md3 as md3
import c3_palette_md3_stage as stage
import pytest
from PIL import Image
from test_c3_palette_lms import make_pair, named, selected
from test_c3_palette_push import ACK, HELLO, SUBSCRIBE, C, S, tag, wire_event
from test_c3_status_lms import MAC, Event, fixture, snapshot

CDN = "https://i.scdn.co/image/"
MAGENTA = (154, 23, 89)
ACTIVE = bytes((3, 28, 1, 21, 149, 110, 123, 84, 84, 135))
# PNG input retains an opaque core but must never contribute the transparent red.
THUMB = NS(primary=(202, 79, 161), to_dict=dict)


def blob(color: tuple[int, int, int] = MAGENTA) -> bytes:
    with BytesIO() as data:
        image = Image.new("RGBA", (40, 40), (*color, 255))
        image.putpixel((0, 0), (255, 0, 0, 0))
        image.save(data, "PNG")
        return data.getvalue()


class Http:
    """Replace only CDN network I/O; check privacy settings at that boundary."""

    def __init__(self, monkeypatch, responses):
        self.calls = []
        self.closed = []
        self.responses = iter(responses)
        self.started = asyncio.Event()
        outer = self

        class Session:
            def __init__(self, **options):
                assert options["trust_env"] is False
                assert options["auto_decompress"] is False
                assert type(options["cookie_jar"]) is aiohttp.DummyCookieJar
                assert options["timeout"].total == 4
                assert set(options["headers"]) == {"Accept-Encoding", "User-Agent"}
                assert options["headers"]["Accept-Encoding"] == "identity"
                assert set(options) == {
                    "trust_env",
                    "auto_decompress",
                    "cookie_jar",
                    "timeout",
                    "headers",
                }
                self._retry_connection = True

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def get(self, url, **options):
                assert options == {"allow_redirects": False, "ssl": True}
                assert not self._retry_connection
                outer.calls.append(url)
                response = next(outer.responses)

                class Response:
                    async def __aenter__(self):
                        outer.started.set()
                        return response

                    async def __aexit__(self, typ, *_):
                        outer.closed.append(typ)

                return Response()

        monkeypatch.setattr(aiohttp, "ClientSession", Session)


def reply(parts=(), *, status=200, headers=None, length=None, pending=None):
    async def stream(chunk_size):
        assert chunk_size == 32 * 1024
        if pending is not None:
            await pending.wait()
        for part in parts:
            await asyncio.sleep(0)
            yield part

    return NS(
        status=status,
        headers={} if headers is None else headers,
        content_length=length,
        content=NS(iter_chunked=stream),
    )


def pinned(path, want):
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == want, path
    return data


def native(ma_fixture, server, *, cache_hit):
    upstream = ma_fixture / "art-palette-proof/upstream/music_assistant"
    colors_src = pinned(
        upstream / "helpers/colors.py",
        stage.REQUIRED[stage.IMAGE_MODEL.with_name("colors.py")],
    )
    images_src = pinned(
        upstream / "helpers/images.py", stage.REQUIRED[stage.IMAGE_MODEL]
    )
    thumb_cache = OrderedDict()
    thumb_symbols = (
        "create_thumb_hash",
        "_thumb_cache_filename",
        "_get_from_memory_cache",
        "_put_in_memory_cache",
        "_has_alpha",
        "_generate_and_cache_thumb",
    )

    async def source_data(*_):
        return blob()

    async def no_write(*_):
        pass

    images = selected(
        images_src,
        [named(name) for name in thumb_symbols],
        {
            "hashlib": hashlib,
            "cast": cast,
            "_THUMB_CACHE_VERSION": 2,
            "_THUMB_MEMORY_CACHE_MAX": 50,
            "_thumb_memory_cache": thumb_cache,
            "asyncio": asyncio,
            "contextlib": contextlib,
            "Image": Image,
            "BytesIO": BytesIO,
            "UnidentifiedImageError": ValueError,
            "is_svg_data": lambda _: False,
            "detect_image_content_format": lambda _: "png",
            "get_image_data": source_data,
            "_write_thumb_to_disk": no_write,
        },
    )
    native_fetches = []

    async def thumbnail(mass, url, size, provider, *, image_format):
        native_fetches.append(url)
        assert provider == "builtin" and size == 512 and image_format == "jpeg"
        name = images["_thumb_cache_filename"](
            images["create_thumb_hash"](provider, url), size, "JPEG", False
        )
        result = await images["_generate_and_cache_thumb"](
            mass, url, size, provider, "JPEG", "/unused", False
        )
        images["_put_in_memory_cache"](name, result)
        return result

    class Cache:
        async def get(self, *_a, **_kw):
            return THUMB if cache_hit else None

        async def set(self, *_a, **_kw):
            pass

    server.mass.cache = Cache()
    colors = selected(
        colors_src,
        [
            named(name)
            for name in ("_extract_and_cache", "get_palette", "get_palette_for_url")
        ],
        {
            "asyncio": asyncio,
            "MediaItemPalette": NS,
            "MusicAssistantError": RuntimeError,
            "_PALETTE_SOURCE_SIZE": 512,
            "_CACHE_PROVIDER": "palette",
            "_CACHE_EXPIRATION": 90 * 24 * 3600,
            "_extract_imageproxy_id": lambda _: None,
            "create_thumb_hash": images["create_thumb_hash"],
            "get_image_thumb": thumbnail,
            "extract_palette": lambda _: THUMB,
            "join_task": lambda task: task,
        },
    )

    def task(fn, *args, **_):
        return asyncio.create_task(fn(*args))

    server.mass.create_task = task
    native_ctrl = selected(
        pinned(
            ma_fixture / "music_assistant/controllers/players/controller.py",
            "c0bc0048d12377a7378d821d2adb2ac3aff9187f75e834e1450718253b98ea86",
        ),
        [named("_fetch_palette")],
        {"get_palette_for_url": colors["get_palette_for_url"]},
    )
    server.mass.call_later = lambda _delay, fn, *, task_id, **kwargs: fn(**kwargs)
    return (
        NS(**{n: images[n] for n in thumb_symbols}),
        native_fetches,
        lambda url: native_ctrl["_fetch_palette"](
            NS(mass=server.mass, get_player=server.mass.players.get_player),
            MAC,
            url,
            trigger_update=True,
        ),
    )


def play_session(ma_fixture, f):
    """Use Soloist's exact normalized cover and MA's exact source/session model."""
    upstream = ma_fixture / "art-palette-proof/upstream/music_assistant"
    solo = selected(
        pinned(
            ma_fixture / "music_assistant/providers/spotify_connect/soloist/backend.py",
            "57176b27125b0bc3065685e39b0e96e464b7ac0aae2bf7c033bdee8987942adc",
        ),
        [
            named(n)
            for n in (
                "_entity_metadata",
                "_as_dict",
                "_as_str",
                "_identity_title",
                "_entity_name",
                "_nested_entity_name",
                "_creator_name",
                "_cover_url",
            )
        ],
        {"BackendTrackMetadata": lambda **fields: NS(position=None, **fields)},
    )
    provider = selected(
        pinned(
            ma_fixture / "music_assistant/providers/spotify_connect/provider.py",
            "2e0452000f676e8419064aa1a439d2b6f02d203464d6dadee5453b894afc921f",
        ),
        [named("_apply_metadata")],
        {"time": time},
    )
    model = selected(
        pinned(
            upstream / "models/player.py",
            "c1131903b6df6646dedb73b2ac82444c658e237f2d04de14ae9c360209140e0e",
        ),
        [named("__audio_source_media")],
        {
            "final": lambda f: f,
            "PlayerMedia": NS,
            "MediaType": NS(AUDIO_SOURCE="audio_source"),
        },
    )
    sources = selected(
        pinned(
            upstream / "controllers/players/audio_sources.py",
            "f5b041927e1ae6f62d8957df149cbf7ec9d1f9c2f026f041cf461e15cb63bb8f",
        ),
        [named("update_source_metadata")],
        {"time": time},
    )
    session = NS(
        source_id="fixture-source",
        provider_instance_id="fixture-provider",
        player_id=MAC,
        playback_session_id="fixture-playing-session",
        stream_session_id="fixture-render",
        stream_metadata_reported=False,
        stream_metadata=None,
        source=NS(name="fixture", image=None),
        source_uri=None,
    )
    palette = {}

    def publish(*_, **_kw):
        f.player.state.current_media = model["__audio_source_media"](f.player, session)
        f.mass.signal_event(Event.PLAYER_UPDATED, MAC)

    f.player.state.playback_state = "playing"
    f.player.set_resolved_palette = lambda url, value: palette.update({url: value})
    f.player._resolved_palette = palette.get
    f.player.update_state = publish
    f.mass.players.get_audio_source_session = lambda _: session
    f.mass.player_queues = NS()

    def track(label):
        entity = NS(
            uri="spotify:track:" + label * 22,
            decorations={
                "identity": {"name": "Generated fixture"},
                "visual_identity": {
                    "cover": [{"size": "large", "url": CDN + label * 40}]
                },
            },
        )
        daemon = NS(stream_metadata=NS())
        provider["_apply_metadata"](None, daemon, solo["_entity_metadata"](entity))
        owner = NS(_source_sessions={MAC: session}, trigger_player_update=publish)
        sources["update_source_metadata"](
            owner, MAC, "fixture-source", "fixture-provider", daemon.stream_metadata
        )
        return f.player.state.current_media.image_url

    return track


@pytest.mark.parametrize(
    "scenario",
    ["sqlite", "ready-during-disk", "cold", "cancel", "failed", "paused", "mutable"],
)
def test_soloist_sqlite_palette_hit_after_restart(
    ma_fixture, tmp_path, monkeypatch, scenario
):
    cache_hit = scenario != "cold"

    async def replay():
        f = fixture(ma_fixture)
        f.mass.loop = asyncio.get_running_loop()
        f.mass.storage_path = f.mass.cache_path = tmp_path
        make_pair(tmp_path)
        thumb, native_fetches, native_ready = native(ma_fixture, f, cache_hit=cache_hit)
        pending = asyncio.Event() if scenario == "cancel" else None
        replies = [reply([blob()], pending=pending), reply([blob()])]
        if scenario == "failed":
            replies = [reply(status=404)]
        http = Http(monkeypatch, replies)
        queued_disk, release_disk = threading.Event(), threading.Event()
        if scenario == "ready-during-disk":

            def disk_miss(*_):
                queued_disk.set()
                assert release_disk.wait(2)

            monkeypatch.setattr(md3, "_disk_thumb", disk_miss)
        track = play_session(ma_fixture, f)
        url = track("z" if scenario == "mutable" else "a")
        if scenario == "paused":
            f.player.state.playback_state = "paused"
        feed = md3.MaterialFeed(
            f.status,
            c3_palette_lms._Pairing.load(tmp_path),
            md3.art.PaletteRoute(MAC),
            backend_ready=True,
            thumb=thumb,
        )
        feed.entropy = lambda _: S
        feed.attach()
        server = await asyncio.start_server(f.cli._handle_cli_client, "127.0.0.1", 0)
        r, w = await asyncio.open_connection(
            "127.0.0.1", server.sockets[0].getsockname()[1]
        )

        async def line():
            return (await asyncio.wait_for(r.readline(), 0.6)).decode().strip()

        async def tx(command):
            w.write(command.encode() + b"\n")
            await w.drain()
            return await line()

        async def color():
            while " c3state1 " in (value := await line()):
                snapshot(value)
            return wire_event(value)

        try:
            assert unquote(await tx(f"{MAC} c3listen1 ?")).endswith(" c3listen1 ok")
            assert snapshot(await line())[1]["mode"] == (
                "pause" if scenario == "paused" else "play"
            )
            assert (await tx("c3pal2 h" + C.hex() + HELLO + " ?")).endswith(
                " s" + S.hex() + tag(b"challenge").hex()
            )
            assert (await tx("c3pal2 a" + SUBSCRIBE + " ?")).endswith(" k" + ACK)
            assert await color() == (0, 0, c3_palette_lms.CLEAR)
            assert (
                not http.calls
            )  # Cold current state hasn't reported native readiness.
            if scenario == "ready-during-disk":
                assert await asyncio.to_thread(queued_disk.wait, 1)
            await native_ready(url)
            if scenario == "ready-during-disk":
                # The ready event gets handled before the earlier cold read returns.
                for _ in range(3):
                    await asyncio.sleep(0)
                assert feed._wanted is not None and feed._wanted.cover.native_ready
                release_disk.set()
            wanted = (
                [url] if cache_hit and scenario not in ("paused", "mutable") else []
            )
            if scenario == "cancel":
                await asyncio.wait_for(http.started.wait(), 0.3)
                current = track("b")
                await native_ready(current)
                wanted.append(current)
            if scenario == "failed":
                await asyncio.wait_for(http.started.wait(), 1)
            if scenario in ("failed", "paused", "mutable"):
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(color(), 0.1)
            else:
                assert await color() == (1, 0, ACTIVE)
            assert http.calls == wanted
            assert native_fetches == ([] if cache_hit else [url])
            if scenario == "cancel":
                assert http.closed == [asyncio.CancelledError, None]

            for _ in range(3):
                f.player.update_state(force_update=True)
                await asyncio.sleep(0)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(color(), 0.05)
            assert http.calls == wanted
        finally:
            release_disk.set()
            feed.close()
            f.status.close()
            if feed._job is not None:
                await feed._job
            w.close()
            await w.wait_closed()
            server.close()
            await server.wait_closed()

    asyncio.run(replay())


@pytest.mark.parametrize(
    "response",
    [
        reply(status=302, headers={"Location": "https://outside.invalid"}),
        reply(headers={"Content-Encoding": "gzip"}),
        reply(length=md3.vibrant.MAX_BYTES + 1),
        reply([b"x" * (32 * 1024)] * 65),
        reply(status=404),
    ],
)
def test_cdn_rejects_redirect_compression_size_and_http_error(monkeypatch, response):
    async def replay():
        http = Http(monkeypatch, [response])
        assert await md3._read_current_cdn(CDN + "a" * 40, lambda: True) is None
        assert http.calls == [CDN + "a" * 40]

    asyncio.run(replay())


def test_no_active_no_strict_url_no_request(monkeypatch):
    async def replay():
        http = Http(monkeypatch, [])
        for bad in (
            "http://i.scdn.co/image/" + "a" * 40,
            "https://i.scdn.co:443/image/" + "a" * 40,
            "https://i.scdn.co/image/" + "a" * 40 + "?extra",
            "https://me:secret@i.scdn.co/image/" + "a" * 40,
            "https://i.scdn.co.outside.invalid/image/" + "a" * 40,
        ):
            assert await md3._read_current_cdn(bad, lambda: True) is None
        assert await md3._read_current_cdn(CDN + "a" * 40, lambda: False) is None
        assert not http.calls

    asyncio.run(replay())


def test_cdn_decoded_size_gate():
    with BytesIO() as out:
        Image.new("RGB", (2049, 8), MAGENTA).save(out, "PNG")
        assert md3._as_native_thumb(out.getvalue(), lambda _: False) is None


def test_cdn_drift_does_not_open_network(monkeypatch):
    async def replay():
        http = Http(monkeypatch, [])
        monkeypatch.setattr(md3, "version", lambda _: "3.14.99")
        assert await md3._read_current_cdn(CDN + "a" * 40, lambda: True) is None
        assert not http.calls

    asyncio.run(replay())
