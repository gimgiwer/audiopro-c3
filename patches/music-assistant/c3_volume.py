"""Stage or manage the version-pinned C3 volume bridge."""

from __future__ import annotations

import argparse
import fcntl
import os
import sys
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from tempfile import NamedTemporaryFile

SLIM = Path("music_assistant/providers/squeezelite/provider.py")
SPOTIFY = Path("music_assistant/providers/spotify_connect/provider.py")
BACKEND = Path("music_assistant/providers/spotify_connect/soloist/backend.py")
CLI = Path("aioslimproto/cli.py")
STOCK = {
    SLIM: "9cb4a8df9c4ccf60e59675ce4b14541dbb054149f362297ef3441eda2ee918e9",
    SPOTIFY: "2e0452000f676e8419064aa1a439d2b6f02d203464d6dadee5453b894afc921f",
    BACKEND: "57176b27125b0bc3065685e39b0e96e464b7ac0aae2bf7c033bdee8987942adc",
    CLI: "7423d388054efee35191f9a815d9c5453a14536f4e5860e579d774ae3d988f8c",
}

SLIM_HANDLER = """
    async def _handle_c3_mixer(self, command: SlimCLICommand) -> None:
        # The built-in mixer bypasses the AudioSource volume callback.
        if (
            command.player_id != C3_PLAYER_ID
            or command.command != "mixer"
            or len(command.args) != 2
            or command.args[0] != "volume"
            or command.kwargs
        ):
            raise NotImplementedError
        players = self.mass.players
        if not (player := players.get_player(C3_PLAYER_ID)):
            raise NotImplementedError
        value = command.args[1]
        if isinstance(value, int) and value >= 0:
            target = value
        elif isinstance(value, int) or (
            isinstance(value, str)
            and value.startswith("+") and value[1:].isascii()
            and value[1:].isdigit()
        ):
            base = players._volume_nudge_base(player)
            if base is None:
                raise NotImplementedError
            target = base + int(value)
        else:
            raise NotImplementedError
        await players.cmd_volume_set(C3_PLAYER_ID, max(0, min(100, target)))

"""

ECHO_RECEIVED = """        if daemon.in_use_by_player == C3_PLAYER_ID:
            now = time.monotonic()
            while daemon.c3_volume_echoes and daemon.c3_volume_echoes[0][1] <= now:
                daemon.c3_volume_echoes.popleft()
            if ack := next((x for x in daemon.c3_volume_echoes if x[0] == volume), None):
                daemon.c3_volume_echoes.remove(ack)
                return
"""

ECHO_SENT = """        ack = None
        if (
            daemon.player_id == C3_PLAYER_ID
            and daemon.in_use_by_player == C3_PLAYER_ID
            and self._resolve_volume_mode() == VOLUME_MODE_SYNC_SPOTIFY
            and isinstance(daemon.backend, SoloistBackend)
        ):
            # Older echoes can follow a newer command during a rapid panel nudge.
            ack = (volume, time.monotonic() + C3_VOLUME_ECHO_TTL_S)
            daemon.c3_volume_echoes.append(ack)
"""

ECHO_FAILED = """            if ack is not None:
                with suppress(ValueError):
                    daemon.c3_volume_echoes.remove(ack)
"""


def replace(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"anchor drift: {old.strip()!r}")
    return text.replace(old, new)


def slim_candidate(text: str) -> str:
    text = replace(
        text,
        "    from aioslimproto.client import SlimClient\n",
        "    from aioslimproto.cli import SlimCLICommand\n"
        "    from aioslimproto.client import SlimClient\n\n"
        'C3_PLAYER_ID = "02:00:00:00:00:57"\n',
    )
    anchor = "            control_port=control_port,\n        )\n"
    text = replace(
        text,
        anchor,
        anchor + "        self.slimproto.cli.command_handler = self._handle_c3_mixer\n",
    )
    anchor = "\n    async def loaded_in_mass("
    return replace(text, anchor, SLIM_HANDLER + anchor[1:])


def spotify_candidate(text: str) -> str:
    text = replace(
        text,
        "from contextlib import suppress\n",
        "from collections import deque\nfrom contextlib import suppress\n",
    )
    anchor = 'CONF_VOLUME_MODE = "volume_mode"\n'
    text = replace(
        text,
        anchor,
        anchor
        + '\nC3_PLAYER_ID: Final = "02:00:00:00:00:57"\nC3_VOLUME_ECHO_TTL_S: Final = 0.4\n',
    )
    anchor = "    last_volume_sent: int | None = None\n"
    text = replace(
        text,
        anchor,
        anchor + "    c3_volume_echoes: deque[tuple[int, float]] = field(\n"
        "        default_factory=lambda: deque(maxlen=16)\n"
        "    )\n",
    )
    anchor = "        # Ignore our own echo: the backend emits a 'volume' event"
    text = replace(text, anchor, ECHO_RECEIVED + anchor)
    anchor = "        previous_volume = daemon.last_volume_sent\n        # Record BEFORE the call:"
    text = replace(text, anchor, ECHO_SENT + anchor)
    anchor = "        except Exception:\n            # restore on failure so a retry"
    text = replace(
        text,
        anchor,
        "        except Exception:\n"
        + ECHO_FAILED
        + "            # restore on failure so a retry",
    )
    anchor = "        daemon.active_player_id = None\n        daemon.in_use_by_player = None\n"
    text = replace(text, anchor, anchor + "        daemon.c3_volume_echoes.clear()\n")
    anchor = "        if daemon.in_use_by_player == owner_player_id:\n            daemon.in_use_by_player = None\n"
    return replace(
        text, anchor, anchor + "            daemon.c3_volume_echoes.clear()\n"
    )


def backend_candidate(text: str) -> str:
    start = text.index("async def _handle_volume_changed(")
    end = text.index("    def _translate_event(", start)
    old = (
        "            await self._event_callback(\n"
        "                self._make_event(BackendEventType.VOLUME, volume=max(0, volume))\n"
        "            )\n"
    )
    new = (
        "            event = self._make_event(BackendEventType.VOLUME, volume=max(0, volume))\n"
        "            if self._sink_prefix != C3_SINK_PREFIX:\n"
        "                await self._event_callback(event)\n"
        "                return\n"
        "        # MA holds its volume lock while sending a panel change to this backend.\n"
        "        await self._event_callback(event)\n"
    )
    from_method = text[start:end]
    text = text[:start] + replace(from_method, old, new) + text[end:]
    anchor = 'VOLUME_MODE_PLAYER_ONLY: Final = "player_only"\n'
    return replace(
        text,
        anchor,
        anchor + 'C3_SINK_PREFIX: Final = "spotify_connect_02_22_6c_b8_85_ac"\n',
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("new_stage_dir", type=Path)
    args = parser.parse_args()
    stock = {path: (args.fixture / path).read_bytes() for path in STOCK}
    for path, digest in STOCK.items():
        if sha256(stock[path]).hexdigest() != digest:
            parser.error(f"unexpected SHA for {path}")
    candidates = {
        SLIM: slim_candidate(stock[SLIM].decode()).encode(),
        SPOTIFY: spotify_candidate(stock[SPOTIFY].decode()).encode(),
        BACKEND: backend_candidate(stock[BACKEND].decode()).encode(),
    }
    for path, data in candidates.items():
        compile(data, str(path), "exec")
    args.new_stage_dir.mkdir(mode=0o700)
    for rel, candidate in candidates.items():
        for label, blob in (("stock", stock[rel]), ("candidate", candidate)):
            path = args.new_stage_dir / label / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(blob)
            print(f"{sha256(path.read_bytes()).hexdigest()}  {path}")


CANDIDATE = {
    BACKEND: "5fe5fbf0ba1788f6438b22a0a71514425661d386de8bc69dee7761812438d525",
    SLIM: "1efbdeab825fa6cff91886742e63f82654cd8d8daee584ba43eb983a09f30139",
    SPOTIFY: "698119b0045302226fd9f1f9cf379e459f47493bdd63092eb371f69f2a65fa0d",
}
TRANSPORT = Path("music_assistant/providers/squeezelite/player.py")
TRANSPORT_HASH = "e96ba35400ddc385393977d3c4acbe9c2046543dc6e0a6995574f8299aaf9d8c"
BACKUP_SUFFIX = ".c3-volume-stock"


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name} is not a regular file")
    return path.read_bytes()


def replace_regular(path: Path, before: bytes, after: bytes) -> None:
    compile(after, str(path), "exec")
    info = path.stat()
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as staged:
        staged.write(after)
        staged.flush()
        os.fchown(staged.fileno(), info.st_uid, info.st_gid)
        os.fchmod(staged.fileno(), info.st_mode & 0o777)
        os.fsync(staged.fileno())
        if read_regular(path) != before:
            raise ValueError(f"{path.name} changed during staging")
        os.replace(staged.name, path)


def transaction(files: dict[Path, tuple[bytes, bytes]]) -> None:
    applied = []
    try:
        for path, (before, after) in files.items():
            if before != after:
                replace_regular(path, before, after)
                applied.append(path)
    except (OSError, ValueError):
        for path in reversed(applied):
            before, after = files[path]
            replace_regular(path, after, before)
        raise


def install(action: str, root: Path) -> int:
    if digest(read_regular(root / CLI)) != STOCK[CLI]:
        raise ValueError("unrecognized aioslimproto CLI")
    if (
        action != "--rollback"
        and digest(read_regular(root / TRANSPORT)) != TRANSPORT_HASH
    ):
        raise ValueError("existing C3 transport patch is not the expected version")

    files = {}
    kinds = []
    backups = []
    for rel, candidate_hash in CANDIDATE.items():
        path = root / rel
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        src = read_regular(path)
        got = digest(src)
        if got == STOCK[rel]:
            kind = "stock"
        elif got == candidate_hash:
            kind = "patched"
        else:
            raise ValueError(f"unrecognized {rel}: {got}")
        kinds.append(kind)
        orig = src if kind == "stock" else read_regular(backup)
        if backup.exists() or backup.is_symlink():
            if digest(read_regular(backup)) != STOCK[rel]:
                raise ValueError(f"backup drift: {rel}")
        elif action == "--apply":
            backups.append((backup, orig))
        if action == "--apply" and kind == "stock":
            update = {
                SLIM: slim_candidate,
                SPOTIFY: spotify_candidate,
                BACKEND: backend_candidate,
            }[rel]
            dst = update(src.decode()).encode()
            if digest(dst) != candidate_hash:
                raise ValueError(f"unexpected candidate: {rel}")
        elif action == "--rollback":
            dst = orig
        else:
            dst = src
        compile(dst, str(rel), "exec")
        files[path] = src, dst
        print(f"{kind}: {rel} {got}")

    if len(set(kinds)) != 1 and action != "--rollback":
        raise ValueError("partial installation; run --rollback before reapplying")
    if action == "--check":
        return 0 if kinds[0] == "patched" else 1

    for backup, orig in backups:
        with backup.open("xb") as file:
            file.write(orig)
            file.flush()
            os.fsync(file.fileno())
        if read_regular(backup) != orig:
            raise ValueError(f"could not verify backup: {backup.name}")
    transaction(files)
    for path, (_, expected) in files.items():
        if read_regular(path) != expected:
            raise ValueError(f"post-write check failed for {path.name}")
    return 0


def installed_package_root() -> Path:
    ma = distribution("music_assistant")
    cli = distribution("aioslimproto")
    print(f"MA {ma.version}, aioslimproto {cli.version}")
    if (ma.version, cli.version) != ("2.10.16", "3.2.3"):
        raise ValueError("unverified MA or aioslimproto release")
    root = ma.locate_file("")
    if not isinstance(root, Path) or cli.locate_file("") != root:
        raise ValueError("not a shared file-based package installation")
    return root


def installed_action(action: str) -> int:
    root = installed_package_root()
    if action == "--check":
        return install(action, root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return install(action, root)
    finally:
        os.close(fd)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("--check", "--apply", "--rollback"):
        try:
            sys.exit(installed_action(sys.argv[1]))
        except (OSError, ValueError, SyntaxError, PackageNotFoundError) as err:
            print(f"C3 volume: {err}", file=sys.stderr)
            sys.exit(2)
    main()
