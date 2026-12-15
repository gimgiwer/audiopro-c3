"""Opt-in MA 2.10.16 palette replies on the existing aioslimproto 3.2.3 CLI."""

from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
import stat
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any


PREFIX = b"c3-palette-lms/v1\0"
COMMAND = "c3pal1"
CLEAR = b"\x01" + bytes(9)
NONCE_TTL_S = 2.0
MIN_HELLO_INTERVAL_S = 0.75
KEY_FILE_ENV = "C3_PALETTE_KEY_FILE"
TARGET_ENV = "C3_PALETTE_PLAYER_MAC"
HEX = re.compile(r"[a-f0-9]+", re.ASCII)
PLAYER = re.compile(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}", re.ASCII)


def _target(value: str) -> bytes:
    if not PLAYER.fullmatch(value):
        raise ValueError("invalid C3 palette player ID")
    target = bytes.fromhex(value.replace(":", ""))
    if not any(target) or target[0] & 1:
        raise ValueError("invalid C3 palette player ID")
    return target


def _read_key(path: str) -> bytes:
    if not os.path.isabs(path):
        raise ValueError("invalid C3 palette key file")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as fp:
        meta = os.fstat(fp.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or stat.S_IMODE(meta.st_mode) not in (0o400, 0o600)
            or meta.st_uid != os.geteuid()
            or meta.st_size != 32
        ):
            raise ValueError("invalid C3 palette key file")
        key = fp.read(33)
    if len(key) != 32 or not any(key):
        raise ValueError("invalid C3 palette key file")
    return key


def _sign(
    key: bytes,
    player: bytes,
    phase: bytes,
    client: bytes,
    server: bytes = b"",
    payload: bytes = b"",
) -> bytes:
    message = PREFIX + phase + b"\0" + player + client + server + payload
    return hmac.digest(key, message, "sha256")


def _decode(value: object, prefix: str, length: int) -> bytes | None:
    # Prefix keeps even decimal-looking values opaque to aioslimproto.parse_value.
    if (
        not isinstance(value, str)
        or len(value) != 1 + length * 2
        or not value.startswith(prefix)
        or not HEX.fullmatch(value[1:])
    ):
        return None
    return bytes.fromhex(value[1:])


def _payload(colors: object) -> bytes:
    if (
        not isinstance(colors, tuple)
        or len(colors) != 3
        or not all(
            isinstance(rgb, tuple)
            and len(rgb) == 3
            and all(type(value) is int and 0 <= value <= 255 for value in rgb)
            for rgb in colors
        )
    ):
        return CLEAR
    return b"\x03" + bytes(channel for rgb in colors for channel in rgb)


@dataclass(slots=True)
class _Connection:
    task: asyncio.Task
    nonce: tuple[bytes, bytes, float] | None = None
    next_hello: float = float("-inf")


class PaletteCLI:
    """Own ephemeral TCP state only; no task, listener, or secret in a CLI line."""

    def __init__(
        self,
        key: bytes,
        target: bytes,
        snapshot: Callable[[], object],
        *,
        clock: Callable[[], float] = time.monotonic,
        entropy: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        self._key = key
        self._target = target
        self._snapshot = snapshot
        self._clock = clock
        self._entropy = entropy
        self._connection: ContextVar[_Connection | None] = ContextVar(
            "c3pal1_connection", default=None
        )

    def attach(self, cli: Any) -> None:
        """Attach before SlimProtoCLI.start captures its instance TCP handler."""
        original_client = cli._handle_cli_client
        original_command = cli.command_handler

        async def tcp_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            task = asyncio.current_task()
            assert task is not None
            state = _Connection(task)
            token = self._connection.set(state)
            try:
                await original_client(reader, writer)
            finally:
                state.nonce = None
                self._connection.reset(token)

        def dispatch(command: Any) -> object:
            if command.command == COMMAND:
                return self._handle(command)
            if original_command is None:
                raise NotImplementedError
            # aioslimproto retains its own callback await and fallthrough logic.
            return original_command(command)

        cli._handle_cli_client = tcp_client
        cli.command_handler = dispatch

    def _tag(
        self, phase: bytes, client: bytes, server: bytes = b"", payload: bytes = b""
    ) -> bytes:
        return _sign(self._key, self._target, phase, client, server, payload)

    def _handle(self, command: Any) -> str:
        state = self._connection.get()
        if (
            state is None
            or state.task is not asyncio.current_task()
            or command.player_id is not None
            or command.kwargs
            or len(command.args) != 2
            or command.args[1] != "?"
        ):
            return "x"  # Consume this command only, with no PLAYER_CLI_EVENT fallback.
        now = self._clock()
        value = command.args[0]
        if (hello := _decode(value, "h", 48)) is not None:
            return self._hello(state, now, hello)
        if (proof := _decode(value, "a", 32)) is not None:
            return self._fetch(state, now, proof)
        return "x"

    def _hello(self, state: _Connection, now: float, hello: bytes) -> str:
        client, tag = hello[:16], hello[16:]
        if (
            now < state.next_hello
            or not any(client)
            or not hmac.compare_digest(self._tag(b"hello", client), tag)
        ):
            return "x"
        state.next_hello = now + MIN_HELLO_INTERVAL_S
        try:
            server = self._entropy(16)
        except OSError:
            state.nonce = None
            return "x"
        if len(server) != 16 or not any(server):
            state.nonce = None
            return "x"
        state.nonce = client, server, now + NONCE_TTL_S
        return "s" + (server + self._tag(b"challenge", client, server)).hex()

    def _fetch(self, state: _Connection, now: float, proof: bytes) -> str:
        if state.nonce is None:
            return "x"
        client, server, deadline = state.nonce
        if now >= deadline:
            state.nonce = None
            return "x"
        if not hmac.compare_digest(self._tag(b"fetch", client, server), proof):
            return "x"
        state.nonce = None  # Consume before reading MA state or constructing any reply.
        try:
            payload = _payload(self._snapshot())
        except Exception:  # noqa: BLE001
            # One optional metadata error must not disconnect the speaker's panel
            # controls. Do not log player objects, URLs, titles, or secrets.
            payload = CLEAR
        return "p" + (payload + self._tag(b"palette", client, server, payload)).hex()


def configure(
    provider: Any, cli: Any, player_type: type, route_factory: Callable[[str], Any]
) -> bool:
    """Bind one direct, connected player with explicit private configuration."""
    path = os.environ.get(KEY_FILE_ENV)
    if not path:
        return False
    player_id = os.environ.get(TARGET_ENV, "")
    try:
        target = _target(player_id)
        key = _read_key(path)
    except (OSError, ValueError):
        provider.logger.warning(
            "Optional C3 palette disabled: invalid private configuration"
        )
        return False

    route = route_factory(player_id)
    mass = provider.mass

    def snapshot() -> object:
        player = mass.players.get_player(player_id)
        # A detached player or an old SlimClient must not retain its last color.
        if (
            mass.closing
            or not isinstance(player, player_type)
            or player.provider is not provider
            or not player.client.connected
            or cli.server.get_player(player_id) is not player.client
        ):
            route.clear()
            return None
        return route.snapshot(mass.players, mass.player_queues)

    PaletteCLI(key, target, snapshot).attach(cli)
    return True
