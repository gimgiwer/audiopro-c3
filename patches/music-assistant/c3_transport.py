"""Run inside the MA container via c3_transport.sh."""

import os
import sys
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from tempfile import NamedTemporaryFile

STOCK = "d5f463a3721760efcfc3bb4d6dc4f9a390474fd5576df8601b33ff48bc625cb9"
INSTALLED = "e96ba35400ddc385393977d3c4acbe9c2046543dc6e0a6995574f8299aaf9d8c"
CLI = "7423d388054efee35191f9a815d9c5453a14536f4e5860e579d774ae3d988f8c"
ANCHOR = b'        event_data = cast("str", event.data)\n'
ROUTE = b"""        if self.player_id == "02:00:00:00:00:57":
            # Spotify Connect owns its queue, so route these before the queue lookup.
            players = self.mass.players
            command = {
                "button play_pause": players.cmd_play_pause,
                "button play": players.cmd_play,
                "button pause": players.cmd_pause,
                "button fwd": players.cmd_next_track,
                "button rew": players.cmd_previous_track,
            }.get(event_data)
            if command is not None:
                await command(self.player_id)
                return
"""


def player_file() -> Path:
    ma = distribution("music_assistant")
    slim = distribution("aioslimproto")
    print(f"Music Assistant {ma.version}, aioslimproto {slim.version}")
    if ma.version != "2.10.16" or slim.version != "3.2.3":
        raise ValueError("unverified release")
    cli = slim.locate_file("aioslimproto/cli.py")
    if sha256(cli.read_bytes()).hexdigest() != CLI:
        raise ValueError("unexpected aioslimproto CLI")
    player = ma.locate_file("music_assistant/providers/squeezelite/player.py")
    if not isinstance(player, Path):
        raise TypeError("not a file-based installation")
    return player


def replace(path: Path, before: bytes, after: bytes) -> None:
    compile(after, str(path), "exec")
    info = path.stat()
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as staged:
        staged.write(after)
        staged.flush()
        os.fchown(staged.fileno(), info.st_uid, info.st_gid)
        os.fchmod(staged.fileno(), info.st_mode & 0o777)
        os.fsync(staged.fileno())
        if path.is_symlink() or path.read_bytes() != before:
            raise ValueError("player.py changed during staging")
        os.replace(staged.name, path)


def main(action: str) -> int:
    if action not in ("--check", "--apply", "--rollback"):
        raise ValueError("expected --check, --apply or --rollback")
    player = player_file()
    backup = player.with_name("player.py.c3-backup")
    if player.is_symlink() or backup.is_symlink():
        raise ValueError("unexpected symlink")
    src = player.read_bytes()
    digest = sha256(src).hexdigest()
    if digest not in (STOCK, INSTALLED):
        raise ValueError(f"unrecognized player.py: {digest}")
    patched = digest == INSTALLED
    if (patched or backup.exists()) and sha256(
        backup.read_bytes()
    ).hexdigest() != STOCK:
        raise ValueError("backup does not match the original")
    print(f"{'patched' if patched else 'stock'} player.py: {digest}")
    if action == "--check":
        return 0 if patched else 1
    if action == "--apply" and not patched:
        result = src.replace(ANCHOR, ANCHOR + ROUTE, 1)
        if sha256(result).hexdigest() != INSTALLED:
            raise ValueError("unexpected patch result")
        if not backup.exists():
            with backup.open("xb") as out:
                out.write(src)
                out.flush()
                os.fsync(out.fileno())
        if backup.read_bytes() != src:
            raise ValueError("backup verification failed")
        replace(player, src, result)
    elif action == "--rollback" and patched:
        replace(player, src, backup.read_bytes())
    expected = INSTALLED if action == "--apply" else STOCK
    if sha256(player.read_bytes()).hexdigest() != expected:
        raise ValueError("post-write verification failed")
    print(f"verified player.py: {expected}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1] if len(sys.argv) == 2 else "--check"))
    except (OSError, TypeError, ValueError, SyntaxError, PackageNotFoundError) as err:
        print(f"C3 transport: {err}", file=sys.stderr)
        sys.exit(2)
