"""Reproduce the two owners waiting on each other's lock."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from test_c3_volume_callbacks import extract

BACKEND = Path("music_assistant/providers/spotify_connect/soloist/backend.py")
DIRECT_C3 = "spotify_connect_02_22_6c_b8_85_ac"


async def replay(source: Path) -> None:
    methods = extract(
        source / BACKEND, ["_handle_volume_changed", "set_volume"], ("C3_SINK_PREFIX",)
    )
    for method in methods.values():
        method.__globals__["VOLUME_MODE_SYNC_SPOTIFY"] = "sync_spotify"
        method.__globals__["BackendEventType"] = NS(VOLUME="volume")
    backend = type("Backend", (), methods)()
    backend._sink_prefix = DIRECT_C3
    backend._volume_mode = "sync_spotify"
    backend._volume_lock = asyncio.Lock()
    ma_lock = asyncio.Lock()
    sink_started = asyncio.Event()
    release_sink = asyncio.Event()
    local_started = asyncio.Event()
    observed = []

    async def set_sink(gain):
        observed.append(("sink", gain))
        sink_started.set()
        await release_sink.wait()

    async def app_event(event):
        async with ma_lock:
            observed.append(("app", event["volume"]))

    async def send_app(volume):
        observed.append(("panel", volume))

    backend._sink = NS(set_volume=set_sink)
    backend._client = NS(set_volume=send_app)
    backend._event_callback = app_event
    backend._make_event = lambda _, **kw: kw

    async def panel():
        async with ma_lock:
            local_started.set()
            await backend.set_volume(52)

    async with asyncio.timeout(0.4):
        async with asyncio.TaskGroup() as task_group:
            task_group.create_task(backend._handle_volume_changed(61))
            await sink_started.wait()
            task_group.create_task(panel())
            await local_started.wait()
            release_sink.set()
    assert observed == [("sink", 163.93), ("panel", 52), ("app", 61)]


def test_no_lock_inversion(volume_stage: Path) -> None:
    asyncio.run(replay(volume_stage / "candidate"))


def test_replay_exposes_stock_deadlock(ma_fixture: Path) -> None:
    with pytest.raises(TimeoutError):
        asyncio.run(replay(ma_fixture))
