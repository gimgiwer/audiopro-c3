"""Offline v2 palette protocol, pinned MA event bus and actual LMS parser."""

from __future__ import annotations

import asyncio
import hmac
import logging
from types import SimpleNamespace as NS
from typing import cast
from urllib.parse import unquote

import c3_palette_lms
import c3_palette_push as push
import c3_palette_push_stage as stage
import c3_volume as volume
import pytest
from test_c3_palette_lms import KEY, RAW_TARGET, make_pair, named, selected, wire_tag
from test_c3_status_install import current, palette_stack  # noqa: F401 - shared fixtures
from test_c3_status_lms import MAC, OTHER, Event, fixture, snapshot

from tools import c3_art_palette as art

C = bytes(range(16))
S = bytes(range(16, 32))
T = bytes(range(32, 48))
HELLO = "0d70db8027be1b27d04d71d3c1bc90a12369fddce50fdb51d85275aec3b5c124"
CHALLENGE = "0b1b904465d2a08ebf3a02c05d01bf3223813826fc472e508a4e19427b91cabf"
SUBSCRIBE = "77d255cccca73cb962745de22a74b4a2c687e2e52b899b13eb285dcd2094be0f"
ACK = "78e44f4d7a1745dfabe95809ffa724b4fd5cdad9c1940812d36b6ea595b8331e"
CLEAR = bytes.fromhex("01000000000000000000")
EXAMPLE = bytes.fromhex("030a0406787a8432400c")
CLEAR0 = (
    "000000000001000000000000000000"
    "f3bb25651735f55c742f8075e9e2b80c0597655993fa47af2927f81a56f29e93"
)
ACTIVE1 = (
    "0000000100030a0406787a8432400c"
    "4d1e8a35b21ba27ded85987d683bdfa022eef839db656eb6fa0309081427ae8d"
)
LEASE2 = (
    "0000000201030a0406787a8432400c"
    "e3d3700294508a64b1631237fdd99f7866d7abbcd2d2a9916faa44d4b12f4a6f"
)


def tag(phase, c=C, s=S, body=b"", key=KEY):
    # Independent client fixture, not the helper's signer.
    return hmac.digest(
        key,
        b"c3-palette-lms/v2\0" + phase + b"\0" + RAW_TARGET + c + s + body,
        "sha256",
    )


def test_literal_cross_language_vectors():
    for phase, s, expected in (
        (b"hello", b"", HELLO),
        (b"challenge", S, CHALLENGE),
        (b"subscribe", S, SUBSCRIBE),
        (b"ack", S, ACK),
    ):
        assert tag(phase, s=s).hex() == expected
        assert push.sign(KEY, RAW_TARGET, phase, C, s).hex() == expected
    for seq, kind, palette, expected in (
        (0, 0, CLEAR, CLEAR0),
        (1, 0, EXAMPLE, ACTIVE1),
        (2, 1, EXAMPLE, LEASE2),
    ):
        body = seq.to_bytes(4, "big") + bytes((kind,)) + palette
        assert (body + tag(b"event", body=body)).hex() == expected


def test_stage_exact_source_preserves_status_and_palette(current, tmp_path):  # noqa: F811
    for path, data in current.event_bundle.items():
        (current.root / path).write_bytes(data)
    before = (current.root / stage.PROVIDER).read_bytes()
    out = tmp_path / "push-staged"
    assert set(stage.stage(current.root, out)) == {stage.PROVIDER, stage.HELPER}
    after = (out / stage.PROVIDER).read_bytes()
    assert (
        after.replace(stage.HOOK.encode(), b"").replace(stage.UNHOOK.encode(), b"")
        == before
    )
    h = current.root / stage.PROVIDER.with_name("c3_status_lms.py")
    h.write_bytes(h.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="c3_status_lms"):
        stage.stage(current.root, tmp_path / "must-not-exist")
    assert not (tmp_path / "must-not-exist").exists()


def wire_event(line, c=C, s=S):
    assert line.startswith("c3pstate2 e")
    blob = bytes.fromhex(line.strip().split()[1][1:])
    assert len(blob) == 47 and hmac.compare_digest(
        blob[15:], tag(b"event", c, s, blob[:15])
    )
    return int.from_bytes(blob[:4], "big"), blob[4], blob[5:15]


def test_native_events_keep_idle_quiet_and_renew_without_art_read(ma_fixture, tmp_path):
    async def replay():
        f = fixture(ma_fixture)
        f.mass.loop = asyncio.get_running_loop()
        f.mass.storage_path = tmp_path
        f.player.provider.logger = logging.getLogger("synthetic-C3")
        assert push.configure(f.status, lambda _: pytest.fail("unpaired")) is None
        pair_file = make_pair(tmp_path)
        route = art.PaletteRoute(MAC)
        calls = []
        native_route = route.snapshot

        def counted(players, queues):
            calls.append("art")
            return native_route(players, queues)

        route.snapshot = counted
        item = NS(queue_item_id="fixture-q1", media_type="track")
        f.mass.players.get_audio_source_session = lambda _: None
        f.mass.players.get_active_queue = lambda _: NS(
            queue_id=MAC, active=True, current_item=item
        )
        f.mass.player_queues = NS(
            queue_data_or_none=lambda _: NS(session_id="test-session")
        )
        f.player.state.current_media = NS(
            source_id=MAC,
            queue_item_id="fixture-q1",
            media_type="track",
            image_url="https://fixture.invalid/art-a",
            palette=NS(primary=(196, 74, 118)),
            title="not-on-palette-wire",
            artist="",
            album="",
        )
        f.player.state.playback_state = "idle"
        # v1 handler remains runnable before v2 takes ownership, but no v1 pull
        # can snapshot the art while a v2 subscription is active.
        old = c3_palette_lms.PaletteCLI(
            KEY,
            RAW_TARGET,
            lambda: pytest.fail("legacy pull reached the art route"),
            authorized=lambda: True,
            entropy=lambda _: b"L" * 16,
        )
        old.attach(f.cli)
        nonces = iter((S, T))
        feed = push.PalettePush(
            f.status,
            c3_palette_lms._Pairing.load(tmp_path),
            route,
            entropy=lambda _: next(nonces),
            renew=0.1,
        )
        feed.attach()
        server = await asyncio.start_server(f.cli._handle_cli_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        writers = []

        async def open_(ip="127.0.0.1"):
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, local_addr=(ip, 0)
            )
            writers.append(writer)
            return reader, writer

        async def tx(writer, line):
            writer.write(line.encode("ascii") + b"\n")
            await writer.drain()

        async def rx(reader):
            return (await asyncio.wait_for(reader.readline(), 0.8)).decode()

        async def silence(reader, duration=0.135):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(nonstatus(reader), duration)

        async def subscribe_status(reader, writer):
            await tx(writer, f"{MAC} c3listen1 ?")
            assert unquote(await rx(reader)).strip() == f"{MAC} c3listen1 ok"
            assert snapshot(await rx(reader))[0] == 0

        async def nonstatus(reader):
            while " c3state1 " in (line := await rx(reader)):
                assert snapshot(line)[0] >= 0
            return line

        async def palette_update(reader, s=S):
            return wire_event(await nonstatus(reader), s=s)

        hello = "c3pal2 h" + C.hex() + HELLO + " ?"
        auth = "c3pal2 a" + SUBSCRIBE + " ?"
        try:
            r, w = await open_()
            await tx(w, hello)
            assert (await rx(r)).strip().endswith(" x")
            foreign_r, foreign_w = await open_("127.0.0.2")
            await tx(foreign_w, f"{MAC} c3listen1 ?")
            assert (await rx(foreign_r)).strip().endswith(" x")
            await tx(foreign_w, hello)
            assert (await rx(foreign_r)).strip().endswith(" x")
            await subscribe_status(r, w)
            legacy_hello = "c3pal1 h" + (C + wire_tag("hello", C)).hex() + " ?"
            await tx(w, legacy_hello)
            assert (
                (await rx(r))
                .strip()
                .endswith(
                    " s" + (b"L" * 16 + wire_tag("challenge", C, b"L" * 16)).hex()
                )
            )
            await tx(w, "c3pal2 h" + C.hex() + "00" * 32 + " ?")
            assert (await rx(r)).strip().endswith(" x")
            await tx(w, hello)
            assert (await rx(r)).strip().endswith(" s" + S.hex() + CHALLENGE)
            await tx(w, auth)
            assert (await rx(r)).strip().endswith(" k" + ACK)
            first = (await rx(r)).strip()
            assert first == "c3pstate2 e" + CLEAR0
            f.mass.signal_event(Event.PLAYER_UPDATED, OTHER, data=NS(stale=True))
            assert feed.active is not None and feed.active.lease is None
            await silence(r)
            assert calls == []
            await tx(w, auth)
            assert (await rx(r)).strip().endswith(" x")
            await tx(w, "c3pal1 a" + wire_tag("fetch", C, b"L" * 16).hex() + " ?")
            assert (await rx(r)).strip().endswith(" x")
            f.player.state.playback_state = "playing"
            # Force the otherwise unordered Python set to deliver palette first.
            feed._event(NS(object_id=MAC))
            f.status._player_event(NS(object_id=MAC))
            assert snapshot(await rx(r))[1]["mode"] == "play"
            seq, kind, colors = await palette_update(r)
            assert (seq, kind, colors[0]) == (1, 0, 3)
            assert len(calls) == 1
            assert await palette_update(r) == (2, 1, colors)
            assert await palette_update(r) == (3, 1, colors)
            assert len(calls) == 1  # Cached lease has no image/palette reads.
            # Transition with no current art must clear even if playback stays active.
            item.queue_item_id = "fixture-q2"
            media = f.player.state.current_media
            media.queue_item_id, media.image_url, media.palette = (
                item.queue_item_id,
                "",
                None,
            )
            f.mass.signal_event(Event.PLAYER_UPDATED, MAC, data=NS(image_url="old"))
            seq, kind, payload = await palette_update(r)
            assert (seq, kind, payload) == (4, 0, CLEAR)
            assert feed.active is not None and feed.active.lease is None
            await silence(r)
            media.image_url = "https://fixture.invalid/art-b"

            async def extract(_mass, _image):
                return NS(primary=(76, 158, 220))

            # The exact async MA callback discards late artwork before it can
            # even schedule the native PlayerUpdated event for the new track.
            host = (
                ma_fixture / "music_assistant/controllers/players/controller.py"
            ).read_bytes()
            assert volume.digest(host) == (
                "c0bc0048d12377a7378d821d2adb2ac3aff9187f75e834e1450718253b98ea86"
            )
            fetch = selected(
                host, [named("_fetch_palette")], {"get_palette_for_url": extract}
            )["_fetch_palette"]
            f.player.set_resolved_palette = lambda _, colors: setattr(
                media, "palette", colors
            )
            f.player.update_state = lambda **_: f.mass.signal_event(
                Event.PLAYER_UPDATED, MAC
            )
            control = NS(
                get_player=f.mass.players.get_player,
                mass=NS(call_later=lambda _delay, fn, **kw: fn(**kw)),
            )
            await fetch(
                control, MAC, "https://fixture.invalid/art-a", trigger_update=True
            )
            assert media.palette is None
            await silence(r)
            await fetch(control, MAC, media.image_url, trigger_update=True)
            assert (await palette_update(r))[2][0] == 3
            # Revoking pairing sends at most one authenticated clear. Status and
            # numeric mixer continue on the exact same socket.
            pair_file.unlink()
            assert (await palette_update(r))[2] == CLEAR
            assert feed.active is None
            await tx(w, f"{MAC} mixer volume +2")
            assert unquote(await nonstatus(r)).strip() == f"{MAC} mixer volume +2"
            assert snapshot(await rx(r))[1]["mixer volume"] == "54"
            await silence(r)
            w.close()
            await w.wait_closed()
        finally:
            feed.close()
            f.status.close()
            for writer in writers:
                writer.close()
                await writer.wait_closed()
            server.close()
            await server.wait_closed()

    asyncio.run(replay())


def test_replay_uses_current_socket_nonce_and_unauthenticated_json_rejected(
    ma_fixture, tmp_path
):
    async def replay():
        f = fixture(ma_fixture)
        f.mass.loop = asyncio.get_running_loop()
        f.mass.storage_path = tmp_path
        f.mass.player_queues = NS()
        make_pair(tmp_path)
        epoch = iter((S, T))
        feed = push.PalettePush(
            f.status,
            c3_palette_lms._Pairing.load(tmp_path),
            NS(snapshot=lambda *_: None, clear=lambda: None),
            entropy=lambda _: next(epoch),
        )
        feed.attach()
        server = await asyncio.start_server(f.cli._handle_cli_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        hello = "c3pal2 h" + C.hex() + HELLO + " ?"
        auth = "c3pal2 a" + SUBSCRIBE + " ?"
        try:
            assert await f.cli._handle_command(("", hello.split(" "))) == {
                "_c3pal2": "x"
            }
            for nonce in (S, T):
                r, w = await asyncio.open_connection("127.0.0.1", port)

                async def cmd(value, r=r, w=w):
                    w.write(value.encode() + b"\n")
                    await w.drain()
                    return (await asyncio.wait_for(r.readline(), 0.8)).decode().strip()

                try:
                    assert (await cmd(f"{MAC} c3listen1 ?")).endswith(" ok")
                    assert (
                        snapshot((await asyncio.wait_for(r.readline(), 0.8)).decode())[
                            0
                        ]
                        == 0
                    )
                    challenge = await cmd(hello)
                    assert challenge.endswith(
                        " s" + nonce.hex() + tag(b"challenge", s=nonce).hex()
                    )
                    ack = await cmd(auth)
                    if nonce == S:
                        assert ack.endswith(" k" + ACK)
                    else:
                        assert ack.endswith(" x")
                        assert feed.active is None
                finally:
                    w.close()
                    await w.wait_closed()
                await asyncio.sleep(0)
        finally:
            feed.close()
            f.status.close()
            server.close()
            await server.wait_closed()

    asyncio.run(replay())


def test_stale_challenge_and_palette_backpressure_do_not_drop_control(tmp_path):
    async def replay():
        task = asyncio.current_task()
        assert task is not None
        cancelled = []
        transport = NS(
            get_write_buffer_size=lambda: push.status_lms.MAX_PENDING,
            abort=lambda: pytest.fail("optional color feed closed shared transport"),
        )
        writer = NS(
            is_closing=lambda: False,
            transport=transport,
            write=lambda _: pytest.fail("backpressured palette was written"),
            close=lambda: pytest.fail("shared TCP writer was closed"),
        )
        bound = push.status_lms.Connection(cast("asyncio.StreamWriter", writer), task)
        status = push.status_lms.StatusCLI(NS(), type(None), MAC, tuple(Event))
        status.active = bound
        make_pair(tmp_path)
        f = push.PalettePush(status, c3_palette_lms._Pairing.load(tmp_path), None)
        c = push.Connection(task, bound=bound, challenge=(C, S, 2.0))
        assert f._subscribe(c, 2.0, bytes.fromhex(SUBSCRIBE)) == "x"
        assert c.challenge is None and f.active is None
        c.session = C, S
        c.unsubscribe = lambda: cancelled.append(True)
        f.active = c
        assert not f._send(c, 0, CLEAR)
        assert f.active is None and status.active is bound and cancelled == [True]

    asyncio.run(replay())
