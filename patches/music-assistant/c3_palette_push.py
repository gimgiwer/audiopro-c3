"""Opt-in palette events over the already authorized C3 LMS status connection."""

from __future__ import annotations

import asyncio
import hmac
import secrets
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    import c3_palette_lms as legacy
    import c3_status_lms as status_lms
else:
    sibling = f"{__package__}." if __package__ else ""
    legacy = import_module(sibling + "c3_palette_lms")
    status_lms = import_module(sibling + "c3_status_lms")

PREFIX = b"c3-palette-lms/v2\0"
COMMAND = "c3pal2"
EVENT = b"c3pstate2 e"
RENEW_S = 2.0
MAX_SEQ = 0xFFFF_FFFF


def sign(
    key: bytes,
    player: bytes,
    phase: bytes,
    client: bytes,
    server: bytes = b"",
    body: bytes = b"",
) -> bytes:
    return hmac.digest(
        key, PREFIX + phase + b"\0" + player + client + server + body, "sha256"
    )


@dataclass(slots=True, eq=False, repr=False)
class Connection:
    task: asyncio.Task
    bound: status_lms.Connection | None = None
    challenge: tuple[bytes, bytes, float] | None = None
    next_hello: float = float("-inf")
    session: tuple[bytes, bytes] | None = None
    unsubscribe: Callable[[], None] | None = None
    pending: asyncio.Handle | None = None
    lease: asyncio.TimerHandle | None = None
    latest: bytes | None = None
    sequence: int = 0


class PalettePush:
    def __init__(
        self,
        status: status_lms.StatusCLI,
        pair: legacy._Pairing,
        route: Any,
        *,
        entropy: Callable[[int], bytes] = secrets.token_bytes,
        renew: float = RENEW_S,
    ) -> None:
        self.status = status
        self.pair = pair
        self.route = route
        self.entropy = entropy
        self.renew = renew
        self.context: ContextVar[Connection | None] = ContextVar(
            "c3pal2_tcp", default=None
        )
        self.active: Connection | None = None

    def attach(self) -> None:
        cli = self.status.cli
        previous_read, previous_dispatch = cli._handle_cli_client, cli.command_handler

        async def handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            task = asyncio.current_task()
            assert task is not None
            c = Connection(task)
            token = self.context.set(c)
            try:
                await previous_read(reader, writer)
            finally:
                self._forget(c)
                self.context.reset(token)

        def dispatch(command: Any) -> object:
            if command.command == COMMAND:
                return self._request(command)
            if command.command == legacy.COMMAND and self.active is not None:
                return "x"  # No simultaneous legacy pulls while v2 owns the palette.
            if previous_dispatch is None:
                raise NotImplementedError
            return previous_dispatch(command)

        cli._handle_cli_client = handler
        cli.command_handler = dispatch

    def _tag(
        self, phase: bytes, client: bytes, server: bytes = b"", body: bytes = b""
    ) -> bytes:
        return sign(self.pair.key, self.pair.target, phase, client, server, body)

    def _player(self, c: Connection) -> Any:
        bound = c.bound
        if (
            bound is None
            or self.status.active is not bound
            or bound.writer.is_closing()
        ):
            return None
        player = self.status._confirmed_player(bound)
        return player if player is bound.player else None

    def _request(self, command: Any) -> str:
        c, bound = self.context.get(), self.status.context.get()
        if (
            c is None
            or bound is None
            or c.task is not asyncio.current_task()
            or bound.task is not c.task
            or self.status.active is not bound
            or self.active is c
            or command.player_id is not None
            or command.kwargs
            or len(command.args) != 2
            or command.args[1] != "?"
        ):
            return "x"
        c.bound = bound
        now = asyncio.get_running_loop().time()
        if (hello := legacy._decode(command.args[0], "h", 48)) is not None:
            return self._hello(c, now, hello)
        if (proof := legacy._decode(command.args[0], "a", 32)) is not None:
            return self._subscribe(c, now, proof)
        return "x"

    def _hello(self, c: Connection, now: float, hello: bytes) -> str:
        client, tag = hello[:16], hello[16:]
        if (
            now < c.next_hello
            or not any(client)
            or not hmac.compare_digest(self._tag(b"hello", client), tag)
            or self._player(c) is None
            or not self.pair.active()
        ):
            return "x"
        c.challenge = None
        c.next_hello = now + legacy.MIN_HELLO_INTERVAL_S
        try:
            server = self.entropy(16)
        except OSError:
            return "x"
        if len(server) != 16 or not any(server):
            return "x"
        c.challenge = client, server, now + legacy.NONCE_TTL_S
        return "s" + (server + self._tag(b"challenge", client, server)).hex()

    def _subscribe(self, c: Connection, now: float, proof: bytes) -> str:
        if c.challenge is None:
            return "x"
        client, server, deadline = c.challenge
        if now >= deadline:
            c.challenge = None
            return "x"
        if not hmac.compare_digest(self._tag(b"subscribe", client, server), proof):
            return "x"
        c.challenge = None
        if self._player(c) is None or not self.pair.active():
            return "x"
        if self.active is not None:
            self._forget(self.active)
        c.session = client, server
        c.sequence, c.latest = 0, None
        c.unsubscribe = self.status.provider.mass.subscribe(
            self._event, self.status.events, id_filter=self.status.target
        )
        self.active = c
        self._schedule(c)  # Synchronous dispatch writes the native ACK first.
        return "k" + self._tag(b"ack", client, server).hex()

    def _event(self, event: Any) -> None:
        c = self.active
        if c is not None and event.object_id == self.status.target:
            # MA's bus uses an unordered subscriber set. Publish any changed
            # authoritative mode before the color on their shared TCP writer.
            if c.bound is not None and self.status.active is c.bound:
                self.status._schedule(c.bound)
            self._schedule(c)

    def _schedule(self, c: Connection) -> None:
        if c.pending is None:
            c.pending = asyncio.get_running_loop().call_soon(self._snapshot, c)

    @staticmethod
    def _playing(player: Any) -> bool:
        # A lease consults local authorization/playback scalars, never art.
        state = player.state
        return (
            state.powered is not False
            and state.playback_state == "playing"
            and not state.synced_to
            and not state.active_group
            and all(member == player.player_id for member in state.group_members)
        )

    def _snapshot(self, c: Connection) -> None:
        c.pending = None
        player = self._authorized(c)
        if player is None:
            return
        payload = legacy.CLEAR
        if self._playing(player):
            mass = self.status.provider.mass
            try:
                payload = legacy._payload(
                    self.route.snapshot(mass.players, mass.player_queues)
                )
            except Exception:  # noqa: BLE001
                # Metadata cannot interrupt playback/controls or leak through logs.
                self.route.clear()
        else:
            self.route.clear()
        self._full(c, payload)

    def _authorized(self, c: Connection) -> Any:
        if self.active is not c:
            return None
        player = self._player(c)
        if player is None or not self.pair.active():
            self.route.clear()
            # At most a terminal signed clear; never fresh active data after revoke.
            if c.latest not in (None, legacy.CLEAR):
                self._send(c, 0, legacy.CLEAR)
            self._forget(c)
            return None
        return player

    def _full(self, c: Connection, payload: bytes) -> None:
        if c.latest != payload:
            self._cancel_lease(c)
            if not self._send(c, 0, payload):
                return
            c.latest = payload
        self._arm(c)

    def _arm(self, c: Connection) -> None:
        if (
            self.active is c
            and c.lease is None
            and c.latest not in (None, legacy.CLEAR)
        ):
            c.lease = asyncio.get_running_loop().call_later(self.renew, self._renew, c)

    def _renew(self, c: Connection) -> None:
        c.lease = None
        # A scheduled native event wins over a cached visual renewal.
        if c.pending is not None:
            return
        player = self._authorized(c)
        if player is None or c.latest in (None, legacy.CLEAR):
            return
        if not self._playing(player):
            self.route.clear()
            self._full(c, legacy.CLEAR)
        elif self._send(c, 1, c.latest):
            self._arm(c)

    def _send(self, c: Connection, kind: int, payload: bytes) -> bool:
        bound, session = c.bound, c.session
        if (
            bound is None
            or session is None
            or bound.writer.is_closing()
            or c.sequence > MAX_SEQ
            or bound.writer.transport.get_write_buffer_size() >= status_lms.MAX_PENDING
        ):
            self._forget(c)
            return False  # Optional color loss cannot abort the controls TCP stream.
        body = c.sequence.to_bytes(4, "big") + bytes((kind,)) + payload
        blob = body + self._tag(b"event", *session, body)
        try:
            bound.writer.write(EVENT + blob.hex().encode("ascii") + b"\n")
        except (OSError, RuntimeError):
            self._forget(c)
            return False
        c.sequence += 1
        return True

    @staticmethod
    def _cancel_lease(c: Connection) -> None:
        if c.lease is not None:
            c.lease.cancel()
            c.lease = None

    def _forget(self, c: Connection) -> None:
        self._cancel_lease(c)
        if c.pending is not None:
            c.pending.cancel()
            c.pending = None
        if c.unsubscribe is not None:
            cancel, c.unsubscribe = c.unsubscribe, None
            with suppress(KeyError):
                cancel()
        c.challenge = None
        c.session = None
        c.latest = None
        if self.active is c:
            self.active = None

    def close(self) -> None:
        if self.active is not None:
            self._forget(self.active)


def configure(
    status: status_lms.StatusCLI | None, route_factory: Callable[[str], Any]
) -> PalettePush | None:
    if status is None:
        return None
    provider = status.provider
    try:
        pair = legacy._Pairing.load(provider.mass.storage_path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        provider.logger.warning(
            "Optional C3 palette push disabled: invalid private configuration"
        )
        return None
    if pair.target.hex(":") != status.target:
        return None
    push = PalettePush(status, pair, route_factory(status.target))
    push.attach()
    return push
