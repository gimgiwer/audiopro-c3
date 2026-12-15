"""Opt-in MA 2.10.16 palette replies on the existing aioslimproto 3.2.3 CLI."""

from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
import stat
import time
from binascii import unhexlify
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from typing import Any


PREFIX = b"c3-palette-lms/v1\0"
COMMAND = "c3pal1"
CLEAR = b"\x01" + bytes(9)
NONCE_TTL_S = 2.0
MIN_HELLO_INTERVAL_S = 0.75
PAIR_NAME = ".c3-palette-pair"
PAIR_LENGTH = 78
HEX = re.compile(r"[a-f0-9]+", re.ASCII)
PAIR = re.compile(rb"([a-f0-9]{12}) ([a-f0-9]{64})\n", re.ASCII)
PRIVATE_OPEN = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK


def _file_stamp(meta: os.stat_result) -> tuple[int, int, int] | None:
    if (
        not stat.S_ISREG(meta.st_mode)
        or stat.S_IMODE(meta.st_mode) != 0o600
        or meta.st_uid != os.geteuid()
        or meta.st_nlink != 1
        or meta.st_size != PAIR_LENGTH
    ):
        return None
    return meta.st_dev, meta.st_ino, meta.st_ctime_ns


@contextmanager
def _storage_fd(root: Path) -> Generator[int]:
    if not root.is_absolute():
        raise ValueError("invalid C3 palette storage")
    dir_fd = os.open(root, PRIVATE_OPEN | os.O_DIRECTORY)
    try:
        directory = os.fstat(dir_fd)
        if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
            raise ValueError("invalid C3 palette storage")
        yield dir_fd
    finally:
        os.close(dir_fd)


@dataclass(slots=True, repr=False)
class _Pairing:
    path: Path
    target: bytes
    key: bytes
    stamp: tuple[int, int, int]
    revoked: bool = False

    @classmethod
    def load(cls, storage_path: str | Path) -> _Pairing:
        root = Path(storage_path)
        with (
            _storage_fd(root) as dir_fd,
            os.fdopen(os.open(PAIR_NAME, PRIVATE_OPEN, dir_fd=dir_fd), "rb") as fp,
        ):
            stamp = _file_stamp(os.fstat(fp.fileno()))
            if stamp is None:
                raise ValueError("invalid C3 palette pairing")
            data = fp.read(PAIR_LENGTH + 1)
            if _file_stamp(os.fstat(fp.fileno())) != stamp:
                raise ValueError("changed C3 palette pairing")
        match = PAIR.fullmatch(data)
        if match is None:
            raise ValueError("invalid C3 palette pairing")
        target, key = unhexlify(match[1]), unhexlify(match[2])
        if not any(target) or target[0] & 1 or not any(key):
            raise ValueError("invalid C3 palette pairing")
        result = cls(root / PAIR_NAME, target, key, stamp)
        if not result.active():
            raise ValueError("changed C3 palette pairing")
        return result

    def active(self) -> bool:
        if not self.revoked:
            try:
                with _storage_fd(self.path.parent) as dir_fd:
                    meta = os.stat(self.path.name, dir_fd=dir_fd, follow_symlinks=False)
                    self.revoked = _file_stamp(meta) != self.stamp
            except (OSError, ValueError):
                self.revoked = True
        return not self.revoked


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
        authorized: Callable[[], bool],
        clock: Callable[[], float] = time.monotonic,
        entropy: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        self._key = key
        self._target = target
        self._snapshot = snapshot
        self._clock = clock
        self._entropy = entropy
        self._authorized = authorized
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
        if not self._authorized():
            state.nonce = None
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
        if not self._authorized():
            return "x"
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
    mass = provider.mass
    try:
        pair = _Pairing.load(mass.storage_path)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        provider.logger.warning(
            "Optional C3 palette disabled: invalid private configuration"
        )
        return False

    player_id = pair.target.hex(":")
    route = route_factory(player_id)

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

    PaletteCLI(pair.key, pair.target, snapshot, authorized=pair.active).attach(cli)
    return True
