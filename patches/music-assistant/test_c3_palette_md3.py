"""Optional MD3 runtime and immutable cached art on the exact MA/LMS fixtures."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import unquote

import c3_palette_lms
import c3_palette_md3 as md3
import c3_palette_md3_stage as stage
import c3_palette_push as push
import c3_volume as volume
import pytest
from test_c3_palette_lms import make_pair, named, selected
from test_c3_palette_push import ACK, HELLO, SUBSCRIBE, C, S, tag, wire_event
from test_c3_palette_push_install import current, palette_stack, ready  # noqa: F401 - shared fixtures
from test_c3_status_lms import MAC, Event, fixture, snapshot

FIRST = NS(primary=(170, 54, 100), background_dark=(42, 4, 17), on_dark=(245, 180, 218))
LAST = NS(primary=(26, 160, 240), background_dark=(4, 13, 30), on_dark=(133, 216, 250))


def test_exact_stage_only_changes_algorithm_factory(ready, ma_fixture, tmp_path):  # noqa: F811
    original = ready.push_bundle[stage.PROVIDER]
    for path, data in ready.push_bundle.items():
        (ready.root / path).write_bytes(data)
    helpers = ready.root / stage.IMAGE_MODEL.parent
    helpers.mkdir(parents=True, exist_ok=True)
    for name in ("images.py", "colors.py"):
        (helpers / name).write_bytes(
            (
                ma_fixture
                / "art-palette-proof/upstream"
                / stage.IMAGE_MODEL.with_name(name)
            ).read_bytes()
        )
    out = tmp_path / "md3-only"
    assert set(stage.stage(ready.root, out)) == {
        stage.PROVIDER,
        stage.MD3,
        stage.EXTRACTOR,
        stage.VENDOR,
    }
    assert (out / stage.PROVIDER).read_bytes().replace(
        stage.NEW.encode(), stage.OLD.encode()
    ) == original
    assert volume.digest((out / stage.EXTRACTOR).read_bytes()) == stage.EXTRACTOR_SHA
    assert not list(out.rglob(md3.SELECTOR))
    assert not list(out.rglob(c3_palette_lms.PAIR_NAME))
    (helpers / "images.py").write_bytes(b"drift")
    with pytest.raises(ValueError, match="images.py"):
        stage.stage(ready.root, tmp_path / "bad")


def test_optional_private_selection_and_dependency_absence(
    ma_fixture, tmp_path, monkeypatch
):
    f = fixture(ma_fixture)
    f.mass.storage_path = tmp_path
    f.player.provider.logger = logging.getLogger("offline-md3")
    marker = tmp_path / md3.SELECTOR
    make_pair(tmp_path)
    assert not md3._mode(tmp_path)
    baseline = md3.configure(f.status, md3.art.PaletteRoute)
    assert type(baseline) is push.PalettePush
    marker.write_bytes(md3.OPT_IN)
    marker.chmod(0o644)
    with pytest.raises(ValueError, match="Invalid MD3 selector"):
        md3._mode(tmp_path)
    disabled = md3.configure(f.status, md3.art.PaletteRoute)
    assert type(disabled) is md3.MaterialFeed and not disabled._backend_ready
    marker.chmod(0o600)
    assert md3._mode(tmp_path)
    marker.unlink()
    real = tmp_path / "outside"
    real.write_bytes(md3.OPT_IN)
    marker.symlink_to(real)
    with pytest.raises(OSError):
        md3._mode(tmp_path)
    marker.unlink()
    marker.write_bytes(md3.OPT_IN)
    marker.chmod(0o600)
    monkeypatch.setattr(md3, "_backend_ready", lambda: False)
    real_import = md3.import_module
    monkeypatch.setattr(
        md3,
        "import_module",
        lambda name: (
            NS() if name == "music_assistant.helpers.images" else real_import(name)
        ),
    )
    disabled = md3.configure(f.status, md3.art.PaletteRoute)
    assert type(disabled) is md3.MaterialFeed and not disabled._backend_ready


def test_private_cache_is_bounded_and_never_follows_symlinks(tmp_path):
    thumb_name = "a" * 64 + "_512_v2.jpg"
    cache = tmp_path / "thumbnails"
    cache.mkdir()
    img = cache / thumb_name
    img.write_bytes(b"design test bytes")
    assert md3._disk_thumb(cache, thumb_name) == b"design test bytes"
    with img.open("wb") as file:
        file.truncate(md3.vibrant.MAX_BYTES + 1)
    assert md3._disk_thumb(cache, thumb_name) is None
    img.unlink()
    target = tmp_path / "outside"
    target.write_bytes(b"not authorized cache")
    img.symlink_to(target)
    assert md3._disk_thumb(cache, thumb_name) is None
    assert md3._disk_thumb(cache, "../outside") is None
    alias = tmp_path / "alias"
    alias.symlink_to(cache, target_is_directory=True)
    assert md3._disk_thumb(alias, thumb_name) is None
    assert target.read_bytes() == b"not authorized cache"


def test_real_reviewed_vibrant_wheel_to_led_roles():
    image = pytest.importorskip("PIL.Image")
    pytest.importorskip("materialyoucolor")
    assert md3._backend_ready()
    buf = BytesIO()
    image.new("RGB", (36, 36), (154, 23, 89)).save(buf, "PNG")
    roles = md3.vibrant.vibrant_from_artwork(buf.getvalue())
    assert roles is not None
    assert (roles.surface, roles.primary, roles.tertiary) == (
        (33, 2, 25),
        (255, 136, 181),
        (162, 162, 255),
    )
    assert md3.art.led_roles(roles) == ((28, 1, 21), (149, 110, 123), (84, 84, 135))


def _native_thumb(ma_fixture: Path, cache: dict[str, bytes]):
    raw = (ma_fixture / "art-palette-proof/upstream" / stage.IMAGE_MODEL).read_bytes()
    assert volume.digest(raw) == stage.REQUIRED[stage.IMAGE_MODEL]
    names = ("create_thumb_hash", "_thumb_cache_filename", "_get_from_memory_cache")
    methods = selected(
        raw,
        [named(n) for n in names],
        {
            "hashlib": hashlib,
            "_THUMB_CACHE_VERSION": 2,
            "_thumb_memory_cache": cache,
        },
    )
    return NS(**{n: methods[n] for n in names})


def test_md3_stream_clears_and_discards_late_latest_job(ma_fixture, tmp_path):
    async def replay():
        f = fixture(ma_fixture)
        f.mass.loop = asyncio.get_running_loop()
        f.mass.storage_path = f.mass.cache_path = tmp_path
        f.player.state.playback_state = "playing"
        f.player.provider.logger = logging.getLogger("synthetic-C3-md3")
        cache = md3.OrderedDict()
        thumb = _native_thumb(ma_fixture, cache)
        make_pair(tmp_path)
        item = NS(queue_item_id="fixture-q1", media_type="track")
        f.mass.players.get_audio_source_session = lambda _: None
        f.mass.players.get_active_queue = lambda _: NS(
            queue_id=MAC, active=True, current_item=item
        )
        f.mass.player_queues = NS(
            queue_data_or_none=lambda _: NS(session_id="test-session")
        )
        media = NS(
            source_id=MAC,
            queue_item_id="fixture-q1",
            media_type="track",
            image_url="",
            palette=NS(primary=(200, 200, 0)),
            title="not-on-palette-wire",
            artist="",
            album="",
        )
        f.player.state.current_media = media

        def publish(label, body, *, send=True, store=True):
            item.queue_item_id = media.queue_item_id = "fixture-" + label
            media.image_url = "https://i.scdn.co/image/" + label * 40
            key = thumb._thumb_cache_filename(
                thumb.create_thumb_hash("builtin", media.image_url), 512, "JPEG", False
            )
            if store:
                cache[key] = body
            if send:
                f.mass.signal_event(Event.PLAYER_UPDATED, MAC)
            return key

        publish("a", b"first", send=False)
        first_started = threading.Event()
        release = threading.Event()
        calls = []

        def transform(data):
            calls.append(data)
            if data == b"late":
                first_started.set()
                if not release.wait(2):
                    raise AssertionError("bounded test worker unexpectedly timed out")
            return LAST if data == b"final" else FIRST

        feed = md3.MaterialFeed(
            f.status,
            c3_palette_lms._Pairing.load(tmp_path),
            md3.art.PaletteRoute(MAC),
            backend_ready=True,
            thumb=thumb,
            extract=transform,
        )
        feed.entropy = lambda _: S
        feed.attach()
        server = await asyncio.start_server(f.cli._handle_cli_client, "127.0.0.1", 0)
        r, w = await asyncio.open_connection(
            "127.0.0.1", server.sockets[0].getsockname()[1]
        )

        async def receive():
            return (await asyncio.wait_for(r.readline(), 0.8)).decode()

        async def tx(line):
            w.write(line.encode() + b"\n")
            await w.drain()
            return (await receive()).strip()

        async def frame():
            while " c3state1 " in (line := await receive()):
                snapshot(line)
            return wire_event(line)

        def visual(roles):
            return push.legacy._payload(md3.art.led_roles(roles))

        try:
            assert unquote(await tx(f"{MAC} c3listen1 ?")).endswith(" c3listen1 ok")
            assert snapshot(await receive())[1]["mode"] == "play"
            challenge = await tx("c3pal2 h" + C.hex() + HELLO + " ?")
            assert challenge.endswith(" s" + S.hex() + tag(b"challenge").hex())
            assert (await tx("c3pal2 a" + SUBSCRIBE + " ?")).endswith(" k" + ACK)
            assert await frame() == (0, 0, c3_palette_lms.CLEAR)
            assert await frame() == (1, 0, visual(FIRST))
            publish("b", b"late")
            assert await frame() == (2, 0, c3_palette_lms.CLEAR)
            assert await asyncio.to_thread(first_started.wait, 1)
            publish("c", b"superseded")
            await asyncio.sleep(0)
            publish("d", b"final")
            await asyncio.sleep(0.01)
            release.set()
            assert await frame() == (3, 0, visual(LAST))
            assert calls == [b"first", b"late", b"final"]
            # Cached output may have changed native readiness but is sent once.
            f.mass.signal_event(Event.PLAYER_UPDATED, MAC)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(frame(), 0.04)
            title = "https://fixture.invalid/mutable/station"
            media.image_url = title
            f.mass.signal_event(Event.PLAYER_UPDATED, MAC)
            assert await frame() == (4, 0, c3_palette_lms.CLEAR)
            assert calls == [b"first", b"late", b"final"]
            assert unquote(await tx(f"{MAC} mixer volume +2")).endswith(
                " mixer volume +2"
            )
            assert snapshot(await receive())[1]["mixer volume"] == "54"
        finally:
            release.set()
            feed.close()
            f.status.close()
            if feed._job is not None:
                await feed._job
            w.close()
            await w.wait_closed()
            server.close()
            await server.wait_closed()

    asyncio.run(replay())
