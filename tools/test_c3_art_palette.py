"""Palette generation and exact upstream MA 2.10.16 state replays; never fetch art."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import io
import json
import os
import random
import time
from pathlib import Path
from types import SimpleNamespace as NS

import c3_art_palette as art
import pytest

TARGET = "02:00:00:00:00:42"
PROVIDER = "fixture_source"
COVER_A = "https://i.scdn.co/image/" + "a" * 40
COVER_B = "https://i.scdn.co/image/" + "b" * 40
TRACK_A = "spotify:track:" + "a" * 22
TRACK_B = "spotify:track:" + "b" * 22
PALETTE = NS(
    primary=(196, 74, 118),
    accent=(24, 150, 178),
    background_dark=(61, 9, 17),
    on_dark=(245, 200, 190),
)
SECOND = NS(primary=(55, 142, 222), accent=(190, 160, 10))
EMPTY = {"version": 1, "colors": None}
PLAYER_MODEL = "music_assistant/models/player.py"
PLAYER_CTRL = "music_assistant/controllers/players/controller.py"
AUDIO_SOURCES = "music_assistant/controllers/players/audio_sources.py"
COLORS = "music_assistant/helpers/colors.py"
SOLOIST = "music_assistant/providers/spotify_connect/soloist/backend.py"
SPOTIFY = "music_assistant/providers/spotify_connect/provider.py"
LMS = "aioslimproto/cli.py"
MA_HASHES = {
    PLAYER_CTRL: "c0bc0048d12377a7378d821d2adb2ac3aff9187f75e834e1450718253b98ea86",
    PLAYER_MODEL: "c1131903b6df6646dedb73b2ac82444c658e237f2d04de14ae9c360209140e0e",
    AUDIO_SOURCES: "f5b041927e1ae6f62d8957df149cbf7ec9d1f9c2f026f041cf461e15cb63bb8f",
    COLORS: "230c0d9a3e8c591cb00a8c43d665c6c6791f1fc1319a6ff53edba9537eb21b1e",
    SOLOIST: "57176b27125b0bc3065685e39b0e96e464b7ac0aae2bf7c033bdee8987942adc",
    SPOTIFY: "2e0452000f676e8419064aa1a439d2b6f02d203464d6dadee5453b894afc921f",
    LMS: "7423d388054efee35191f9a815d9c5453a14536f4e5860e579d774ae3d988f8c",
}


@pytest.fixture
def upstream() -> Path:
    if not (path := os.getenv("MA_PALETTE_FIXTURE")):
        pytest.skip(
            "set MA_PALETTE_FIXTURE to exact MA 2.10.16/aioslimproto 3.2.3 source"
        )
    return Path(path).resolve(strict=True)


def methods(
    root: Path,
    rel: str,
    names: list[str],
    namespace: dict,
    *,
    constants: tuple[str, ...] = (),
) -> dict:
    file = root / rel
    source = file.read_bytes()
    if rel in MA_HASHES:
        assert hashlib.sha256(source).hexdigest() == MA_HASHES[rel], rel
    tree = ast.parse(source)
    chosen = [
        item
        for item in ast.walk(tree)
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        and item.name in names
    ]
    assert len(chosen) == len(names)
    for item in chosen:
        item.decorator_list.clear()
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in constants
    ]
    future = ast.ImportFrom("__future__", [ast.alias("annotations")], 0)
    snippets = ast.fix_missing_locations(
        ast.Module([future, *assignments, *chosen], [])
    )
    exec(compile(snippets, str(file), "exec"), namespace)  # noqa: S102
    return namespace


class Fixture:
    def __init__(self) -> None:
        self.session = None
        self.media = NS(
            source_id=TARGET,
            queue_item_id="item-1",
            media_type="track",
            image_url="https://fixture.invalid/art-a",
            palette=PALETTE,
            queue_session_id=None,
        )
        self.item = NS(queue_item_id=self.media.queue_item_id, media_type="track")
        self.queue = NS(
            queue_id=TARGET,
            active=True,
            current_item=self.item,
            elapsed_time=0,
            elapsed_time_last_updated=0,
        )
        self.player = NS(
            player_id=TARGET,
            state=NS(
                available=True,
                playback_state="playing",
                current_media=self.media,
                synced_to=None,
                active_group=None,
                group_members=(),
                type="player",
            ),
        )
        self.players = NS(
            get_player=lambda _: self.player,
            get_audio_source_session=lambda _: self.session,
            get_active_queue=lambda _: self.queue,
        )
        self.data = NS(session_id="queue-generation")
        self.queues = NS(queue_data_or_none=lambda _: self.data)
        self.route = art.PaletteRoute(TARGET)

    def update(self, who: str = TARGET) -> dict | None:
        value = self.route.observe(who, self.players, self.queues)
        return value.wire() if value is not None else None


def assert_color(output) -> list:
    assert output and output["version"] == 1 and len(output.keys()) == 2
    assert len(output["colors"]) == 3
    assert all(color.startswith("#") and len(color) == 7 for color in output["colors"])
    return output["colors"]


def test_native_track_dedup_clear_then_new_art_and_no_identity_on_wire() -> None:
    f = Fixture()
    first = assert_color(f.update())
    assert f.update() is None
    assert f.update("other") is None
    f.item.queue_item_id = "item-2"
    assert f.update() == EMPTY  # a late Player update still points at item-1
    f.media.queue_item_id = "item-2"
    f.media.image_url = "https://fixture.invalid/art-b"
    f.media.palette = None
    assert f.update() is None
    f.media.palette = SECOND
    second = assert_color(f.update())
    assert second != first
    assert TARGET not in json.dumps(second)
    f.player.state.playback_state = "paused"
    assert f.update() == EMPTY
    f.player.state.playback_state = "playing"
    assert_color(f.update())
    assert f.route.clear().wire() == EMPTY
    assert f.route.clear() is None


@pytest.mark.parametrize(
    "block", ("unavailable", "sync", "group", "leaders", "protocol", "no-art")
)
def test_inactive_or_other_playback_returns_no_image(block: str) -> None:
    f = Fixture()
    if block == "unavailable":
        f.player.state.available = False
    elif block == "sync":
        f.player.state.synced_to = "fixture-leader"
    elif block == "group":
        f.player.state.active_group = "fixture-group"
    elif block == "leaders":
        f.player.state.group_members = [TARGET, "fixture-member"]
    elif block == "protocol":
        f.player.state.type = "protocol"
    else:
        f.media.image_url = None
    assert f.update() == EMPTY


def test_mutable_alias_is_cleared_across_generations_and_history_is_bounded() -> None:
    f = Fixture()
    assert_color(f.update())
    f.data.session_id = "new-queue-generation"
    assert f.update() == EMPTY
    assert f.update() is None
    for i in range(art.MAX_ARTWORK_KEYS + 8):
        f.media.image_url = f"https://fixture.invalid/art-{i}"
        assert f.update() is None or f.route._last.colors is not None
    assert len(f.route._image_owners) == art.MAX_ARTWORK_KEYS


def test_role_bounds_and_contrast_across_neutral_saturated_and_invalid_colors() -> None:
    rng = random.Random(12)
    colors = [(0, 0, 0), (255, 255, 255), (0, 0, 255), (255, 0, 0), (0, 255, 0)]
    colors += [tuple(rng.randrange(256) for _ in range(3)) for _ in range(400)]
    for color in colors:
        base, high, accent = art.led_roles(NS(primary=color, accent=color))
        assert art.luminance(base) <= art.BASE_Y and max(base) <= art.BASE_PEAK
        assert (
            art.luminance(high) <= art.FOREGROUND_Y and max(high) <= art.FOREGROUND_PEAK
        )
        assert art.luminance(accent) <= art.ACCENT_Y and max(accent) <= art.ACCENT_PEAK
        assert art.contrast(base, high) >= art.MIN_CONTRAST
    assert art.led_roles(NS(primary=(True, 0, 0), accent=(127, 0, 0))) is None
    assert art.led_roles(NS(primary=(256, 0, 0))) is None


def test_stock_lms_current_and_next_rows_carry_url_not_cover_bytes(
    upstream: Path,
) -> None:
    m = methods(upstream, LMS, ["playlist_item_from_media_details"], {})
    row = m["playlist_item_from_media_details"](
        0, NS(url="fixture:/audio", metadata={"image_url": COVER_A})
    )
    assert row["artwork_url"] == COVER_A and row["playlist index"] == 0
    assert not any(isinstance(v, bytes) for v in row.values())
    assert (
        m["playlist_item_from_media_details"](
            1, NS(url="fixture:/next", metadata={})
        ).get("artwork_url")
        == ""
    )


def active_spotify(f: Fixture, upstream: Path):
    f.session = session = NS(
        player_id=TARGET,
        source_id="fixture-source",
        provider_instance_id=PROVIDER,
        playback_session_id="spotify-generation",
        stream_session_id="claimed-stream",
        source_uri="fixture:/source",
        source=NS(name="fixture-source", image="fixture-source-logo"),
        stream_metadata=None,
        stream_metadata_reported=False,
    )
    player_methods = methods(
        upstream,
        PLAYER_MODEL,
        ["__audio_source_media", "_resolved_palette"],
        {"MediaType": NS(AUDIO_SOURCE="audio_source"), "PlayerMedia": NS},
    )
    f.player._resolved_palette = player_methods["_resolved_palette"].__get__(f.player)
    f.player._attr_current_palette_url = None
    f.player._attr_current_palette = None
    f.player.__final_playback_state = ("playing", None, None)
    f.player.mass = NS(
        metadata=NS(get_image_url=lambda *_a, **_kw: "fixture:/source-logo")
    )
    decode = methods(
        upstream,
        SOLOIST,
        [
            "_entity_metadata",
            "_as_dict",
            "_as_str",
            "_identity_title",
            "_creator_name",
            "_nested_entity_name",
            "_entity_name",
            "_cover_url",
        ],
        {"BackendTrackMetadata": lambda **kw: NS(position=0, **kw)},
    )["_entity_metadata"]
    apply = methods(upstream, SPOTIFY, ["_apply_metadata"], {"time": time})[
        "_apply_metadata"
    ]
    signals = []
    publish = methods(
        upstream,
        AUDIO_SOURCES,
        ["update_source_metadata"],
        {"time": time},
    )["update_source_metadata"]
    ctrl = NS(_source_sessions={TARGET: session}, trigger_player_update=signals.append)
    daemon = NS(stream_metadata=NS(title=None))

    def report(track, covers):
        event = NS(uri=track, decorations={"visual_identity": {"cover": covers}})
        apply(None, daemon, decode(event))
        publish(ctrl, TARGET, session.source_id, PROVIDER, daemon.stream_metadata)
        assert signals.pop() == TARGET
        f.player.state.current_media = player_methods["__audio_source_media"](
            f.player, session
        )
        return f.player.state.current_media

    def attach(image, palette):
        f.player._attr_current_palette_url = image
        f.player._attr_current_palette = palette
        f.player.state.current_media = player_methods["__audio_source_media"](
            f.player, session
        )

    return report, attach


def test_exact_spotify_native_publication_replaces_cover_and_ignores_source_logo(
    upstream: Path,
) -> None:
    f = Fixture()
    report, attach = active_spotify(f, upstream)
    media = report(
        TRACK_A, [{"size": "small", "url": COVER_B}, {"size": "large", "url": COVER_A}]
    )
    assert (
        media.image_url == COVER_A
    )  # Exact Soloist prefers the large canonical cover.
    assert f.update() == EMPTY
    attach(COVER_A, PALETTE)
    first = assert_color(f.update())
    # One Spotify session spans tracks; don't use the session alone as the key.
    media = report(TRACK_B, [{"size": "small", "url": COVER_B}])
    assert media.image_url == COVER_B and media.palette is None
    assert f.update() == EMPTY
    attach(COVER_B, SECOND)
    assert assert_color(f.update()) != first
    media = report(TRACK_A, [])
    assert media.image_url == "fixture:/source-logo"
    attach(media.image_url, PALETTE)
    assert f.update() == EMPTY  # A source logo may be colored, but is not album art.


def test_exact_palette_async_guard_does_not_attach_old_image_to_new_track(
    upstream: Path,
) -> None:
    async def replay():
        f = Fixture()
        report, attach = active_spotify(f, upstream)
        report(TRACK_A, [{"url": COVER_A}])
        assert f.update() == EMPTY
        started = asyncio.Event()
        release = asyncio.Event()

        async def extract(_mass, image):
            if image == COVER_A:
                started.set()
                await release.wait()
            return SECOND if image == COVER_B else PALETTE

        ctrl = NS(
            get_player=lambda _: f.player, mass=NS(call_later=lambda *_a, **_kw: None)
        )
        f.player.set_resolved_palette = attach
        f.player.update_state = lambda *_a, **_kw: None
        fetch = methods(
            upstream, PLAYER_CTRL, ["_fetch_palette"], {"get_palette_for_url": extract}
        )["_fetch_palette"]
        old = asyncio.create_task(fetch(ctrl, TARGET, COVER_A, trigger_update=True))
        await started.wait()
        report(TRACK_B, [{"url": COVER_B}])
        release.set()
        await old
        assert f.player.state.current_media.palette is None
        await fetch(ctrl, TARGET, COVER_B, trigger_update=True)
        assert_color(f.update())

    asyncio.run(replay())


def test_generated_cover_through_upstream_mmcq_then_led_adapter(upstream: Path) -> None:
    pil = pytest.importorskip("PIL.Image")
    color_thief = pytest.importorskip("modern_colorthief")
    candidates = [
        "_relative_luminance",
        "_contrast_ratio",
        "_color_distance_sq",
        "_mix",
        "_adjust_until_contrast",
        "_adjust_with_fallback",
        "_extract_candidates",
        "_pick_on_color",
        "_pick_on_color_with_fallback",
        "_pick_accent",
        "_derive_palette",
        "extract_palette",
    ]
    constants = (
        "_PALETTE_QUANTIZE_COLORS",
        "_COLORTHIEF_QUALITY",
        "_MIN_CONTRAST",
        "_PREFERRED_CONTRAST",
        "_MAX_DARK_PICK_CONTRAST",
        "_BACKGROUND_ADJUST_STEPS",
        "_SIMILARITY_THRESHOLD",
    )
    extract = methods(
        upstream,
        COLORS,
        candidates,
        {
            "_mmcq_palette": color_thief.get_palette,
            "MediaItemPalette": lambda **kw: NS(primary=None) if not kw else NS(**kw),
        },
        constants=constants,
    )["extract_palette"]
    generated = pil.new("RGB", (96, 96), (214, 37, 89))
    generated.paste((15, 132, 183), (48, 0, 96, 48))
    generated.paste((205, 192, 106), (48, 48, 96, 96))
    png = io.BytesIO()
    generated.save(png, format="PNG")
    palette = extract(png.getvalue())
    f = Fixture()
    f.media.palette = palette
    assert_color(f.update())
    assert art.led_roles(extract(b"not an image")) is None


def test_identical_heartbeat_does_not_repeat_mapping(monkeypatch) -> None:
    f = Fixture()
    original = art.led_roles
    calls = []

    def spy(palette):
        calls.append(palette)
        return original(palette)

    monkeypatch.setattr(art, "led_roles", spy)
    assert_color(f.update())
    for _ in range(10):
        assert f.update() is None
    assert len(calls) == 1


def test_late_palette_cannot_reuse_mutable_alias_even_if_old_track_had_no_palette() -> (
    None
):
    f = Fixture()
    f.media.palette = None
    assert f.update() == EMPTY
    f.item.queue_item_id = f.media.queue_item_id = "next"
    f.media.palette = PALETTE
    assert f.update() is None


def test_exact_native_queue_state_uses_its_current_item_art(upstream: Path) -> None:
    f = Fixture()
    controller = methods(
        upstream,
        PLAYER_MODEL,
        ["__final_current_media", "_resolved_palette"],
        {"PlayerType": NS(PROTOCOL="protocol"), "PlayerMedia": NS},
    )
    f.item.image = NS(path="fixture:/cover")
    f.item.uri = "fixture:/song"
    f.item.name = "fixture track"
    f.item.duration = 90
    f.item.streamdetails = None
    f.item.media_item = None
    f.player.type = "player"
    f.player.active_source = TARGET
    f.player.__final_active_group = None
    f.player.__final_synced_to = None
    f.player.__final_active_source = TARGET
    f.player.mass = NS(
        players=f.players,
        player_queues=NS(get=lambda _: f.queue),
        metadata=NS(get_image_url=lambda *_a, **_kw: "fixture:/current-cover"),
    )
    f.player._resolved_palette = controller["_resolved_palette"].__get__(f.player)
    f.player._attr_current_palette_url = "fixture:/current-cover"
    f.player._attr_current_palette = PALETTE
    current = controller["__final_current_media"](f.player)
    assert current.image_url == "fixture:/current-cover"
    f.player.state.current_media = current
    assert_color(f.update())
    f.item.image = None
    f.player.state.current_media = controller["__final_current_media"](f.player)
    assert f.update() == EMPTY


def test_same_immutable_spotify_cover_across_tracks_without_flicker(
    upstream: Path,
) -> None:
    f = Fixture()
    report, attach = active_spotify(f, upstream)
    report(TRACK_A, [{"url": COVER_A}])
    attach(COVER_A, PALETTE)
    assert_color(f.update())
    report(TRACK_B, [{"url": COVER_A}])
    assert f.update() is None
    f.session.stream_session_id = None
    assert f.update() == EMPTY
    f.session = None  # The old source-state snapshot alone is insufficient.
    assert f.update() is None
