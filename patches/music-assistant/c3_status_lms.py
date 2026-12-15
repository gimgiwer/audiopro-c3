"""Opt-in MA 2.10.16 status snapshots on the existing aioslimproto TCP CLI."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import stat
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

PLAYER_FILE = ".c3-status-player"
TARGET = re.compile(rb"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}\n", re.ASCII)
COMMANDS = ("c3listen1", "c3status1")
MAX_PENDING = 16384
MODES = {"playing": "play", "buffering": "play", "paused": "pause", "idle": "stop"}
FIELDS = (
    "player_connected",
    "power",
    "mode",
    "mixer volume",
    "title",
    "artist",
    "album",
    "artwork_url",
)
OFFLINE = ("0", "", "stop", "", "", "", "", "")


def selected(storage: str | Path) -> str:
    root = Path(storage)
    if not root.is_absolute():
        raise ValueError("unsafe C3 status storage")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        d = os.fstat(directory)
        if d.st_uid != os.geteuid() or d.st_mode & 0o022:
            raise ValueError("unsafe C3 status storage")
        with os.fdopen(os.open(PLAYER_FILE, flags, dir_fd=directory), "rb") as fp:
            s = os.fstat(fp.fileno())
            if (
                not stat.S_ISREG(s.st_mode)
                or stat.S_IMODE(s.st_mode) != 0o600
                or s.st_uid != os.geteuid()
                or s.st_nlink != 1
                or s.st_size != 18
            ):
                raise ValueError("invalid C3 status selection file")
            data = fp.read(19)
    finally:
        os.close(directory)
    if not TARGET.fullmatch(data):
        raise ValueError("invalid C3 status selection")
    mac = bytes.fromhex(data[:-1].decode().replace(":", ""))
    if not any(mac) or mac[0] & 1:
        raise ValueError("invalid C3 status selection")
    return data[:-1].decode()


def _address(value: object) -> object:
    if not isinstance(value, str):
        return None
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return None
    if addr.is_unspecified:
        return None
    return addr.ipv4_mapped or addr if isinstance(addr, ipaddress.IPv6Address) else addr


def _text(value: object, size: int, *, truncate: bool = True) -> str:
    if not isinstance(value, str) or (not truncate and len(value) > size):
        return ""
    value = value[:size]
    if any(ord(x) < 32 or ord(x) == 127 for x in value):
        return ""
    raw = value.encode("utf-8", errors="ignore")
    complete = raw.decode("utf-8")
    if truncate:
        return raw[:size].decode("utf-8", errors="ignore")
    return complete if complete == value and len(raw) <= size else ""


def projection(player: Any) -> tuple[str, ...]:
    """Use MA's live renderer state, never the LMS status/playlist cache."""
    state = player.state
    power = str(int(state.powered)) if type(state.powered) is bool else ""
    vol = (
        str(state.volume_level)
        if type(state.volume_level) is int and 0 <= state.volume_level <= 100
        else ""
    )
    mode = MODES.get(state.playback_state, "stop")
    media = state.current_media
    # Mode and volume are useful for the local physical renderer; media sourced
    # from a protocol/group parent is not this direct player's own metadata.
    if (
        state.synced_to
        or state.active_group
        or any(member != player.player_id for member in state.group_members)
        or mode == "stop"
        or power == "0"
        or media is None
        or media.source_id != player.player_id
    ):
        fields = ("", "", "", "")
    else:
        fields = (
            _text(media.title, 127),
            _text(media.artist, 127),
            _text(media.album, 127),
            _text(media.image_url, 255, truncate=False),
        )
    return ("1", power, mode, vol, *fields)


def wire(target: str, sequence: int, fields: tuple[str, ...]) -> bytes:
    prefix = f"{quote(target, safe='')} c3state1 {sequence}"
    tokens = " ".join(
        quote(f"{key}:{val}", safe="") for key, val in zip(FIELDS, fields, strict=True)
    )
    return f"{prefix} {tokens}\n".encode("ascii")


@dataclass(slots=True, eq=False)
class Connection:
    writer: asyncio.StreamWriter
    task: asyncio.Task
    player: Any = None
    unsubscribe: Callable[[], None] | None = None
    pending: asyncio.Handle | None = None
    latest: tuple[str, ...] | None = None
    sequence: int = 0
    forced: bool = False


class StatusCLI:
    def __init__(
        self, provider: Any, renderer: type, target: str, events: tuple
    ) -> None:
        self.provider = provider
        self.renderer = renderer
        self.target = target
        self.events = events
        self.active: Connection | None = None
        self.context: ContextVar[Connection | None] = ContextVar(
            "c3status1_connection", default=None
        )
        self.cli: Any = None

    def attach(self, cli: Any) -> None:
        self.cli = cli
        original_read = cli._handle_cli_client
        original_command = cli.command_handler

        async def handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            task = asyncio.current_task()
            assert task is not None
            c = Connection(writer, task)
            token = self.context.set(c)
            try:
                await original_read(reader, writer)
            finally:
                self._forget(c)
                self.context.reset(token)

        def dispatch(command: Any) -> object:
            if command.command in COMMANDS:
                return self._request(command)
            if original_command is None:
                raise NotImplementedError
            return original_command(command)

        cli._handle_cli_client = handler
        cli.command_handler = dispatch

    def _confirmed_player(self, c: Connection) -> Any:
        mass = self.provider.mass
        if mass.closing or self.provider.slimproto is not self.cli.server:
            return None
        player = mass.players.get_player(self.target)
        if (
            not isinstance(player, self.renderer)
            or player.provider is not self.provider
            or player.player_id != self.target
            or not player.state.available
            or not player.state.enabled
            or player.state.type != "player"
            or self.cli.server.get_player(self.target) is not player.client
            or not player.client.connected
        ):
            return None
        peer = c.writer.get_extra_info("peername")
        address = _address(peer[0]) if isinstance(peer, tuple) and peer else None
        if address is None or address != _address(player.client.device_address):
            return None
        return player

    def _request(self, command: Any) -> str:
        c = self.context.get()
        if (
            c is None
            or c.task is not asyncio.current_task()
            or command.player_id != self.target
            or command.args != ["?"]
            or command.kwargs
        ):
            return "x"
        player = self._confirmed_player(c)
        if player is None:
            return "x"
        if command.command == "c3listen1":
            if c is self.active:
                return (
                    "x"  # one initial sync per connection; c3status1 explicitly resyncs
                )
            if self.active is not None:
                self._close(self.active)
            c.player = player
            c.unsubscribe = self.provider.mass.subscribe(
                self._player_event, self.events, id_filter=self.target
            )
            self.active = c
        elif self.active is not c or player is not c.player:
            return "x"
        self._schedule(c, force=True)
        return "ok"

    def _player_event(self, event: Any) -> None:
        if event.object_id == self.target and self.active is not None:
            self._schedule(self.active)

    def _schedule(self, c: Connection, *, force: bool = False) -> None:
        c.forced |= force
        if c.pending is None:
            # command dispatch returns synchronously, so the existing parser
            # writes its ACK before this callback can publish its snapshot.
            c.pending = asyncio.get_running_loop().call_soon(self._emit, c)

    def _emit(self, c: Connection) -> None:
        c.pending = None
        if self.active is not c or c.writer.is_closing():
            self._forget(c)
            return
        player = self._confirmed_player(c)
        lost = player is None or player is not c.player
        fields = OFFLINE if lost else projection(player)
        force, c.forced = c.forced, False
        if force or fields != c.latest:
            if c.writer.transport.get_write_buffer_size() >= MAX_PENDING:
                # No per-client queue and no waiting on a slow subscriber.
                self._forget(c)
                c.writer.transport.abort()
                return
            c.writer.write(wire(self.target, c.sequence, fields))
            c.sequence = (c.sequence + 1) & 0xFFFF_FFFF
            c.latest = fields
        if lost:
            self._close(c)

    def _forget(self, c: Connection) -> None:
        if c.pending is not None:
            c.pending.cancel()
            c.pending = None
        if c.unsubscribe is not None:
            cancel, c.unsubscribe = c.unsubscribe, None
            with suppress(KeyError):
                cancel()
        if self.active is c:
            self.active = None

    def _close(self, c: Connection) -> None:
        self._forget(c)
        c.writer.close()

    def close(self) -> None:
        """Close the single authorized feed before this provider unloads."""
        if self.active is not None:
            self._close(self.active)


def configure(
    provider: Any, cli: Any, renderer: type, events: tuple
) -> StatusCLI | None:
    try:
        target = selected(provider.mass.storage_path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        provider.logger.warning("Optional C3 status disabled: invalid local selection")
        return None
    status = StatusCLI(provider, renderer, target, events)
    status.attach(cli)
    return status
