"""Render exact MA C3 event-status candidate into a new offline directory."""

from __future__ import annotations

import argparse
from pathlib import Path

import c3_palette_install as palette
import c3_volume as volume

START = "        assert self.slimproto is not None  # for type checker\n"
HOOK = """        if self.slimproto.cli.cli_port is not None:
            try:
                from music_assistant_models.enums import EventType

                from .c3_status_lms import configure as configure_c3_status

                self._c3_status_cli = configure_c3_status(
                    self,
                    self.slimproto.cli,
                    SqueezelitePlayer,
                    (EventType.PLAYER_UPDATED, EventType.PLAYER_ADDED, EventType.PLAYER_REMOVED),
                )
            except Exception:
                self.logger.warning("Optional C3 status disabled: hook unavailable")
"""
STOP = "        # Ensure complete cleanup\n        await self._cleanup_server()\n"
UNHOOK = """        if (c3_status := getattr(self, "_c3_status_cli", None)) is not None:
            c3_status.close()
            self._c3_status_cli = None
"""
HELPER = volume.SLIM.with_name("c3_status_lms.py")


def render_provider(current: bytes, cli: bytes) -> bytes:
    if volume.digest(cli) != volume.STOCK[volume.CLI]:
        raise ValueError("unrecognized aioslimproto CLI")
    if volume.digest(current) not in (
        volume.STOCK[volume.SLIM],
        volume.CANDIDATE[volume.SLIM],
        palette.CANDIDATE[volume.SLIM],
    ):
        raise ValueError("unrecognized Squeezelite provider")
    source = volume.replace(current.decode(), START, START + HOOK)
    return volume.replace(source, STOP, UNHOOK + STOP).encode()


def stage(fixture: Path, destination: Path) -> dict[Path, str]:
    source = {
        volume.SLIM: render_provider(
            volume.read_regular(fixture / volume.SLIM),
            volume.read_regular(fixture / volume.CLI),
        ),
        HELPER: Path(__file__).with_name(HELPER.name).read_bytes(),
    }
    for path, data in source.items():
        compile(data, str(path), "exec")
    destination.mkdir(mode=0o700)
    for path, data in source.items():
        final = destination / path
        final.parent.mkdir(parents=True, exist_ok=True)
        with final.open("xb") as fp:
            fp.write(data)
    return {path: volume.digest(data) for path, data in source.items()}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("fixture", type=Path)
    p.add_argument("new_stage_directory", type=Path)
    args = p.parse_args()
    try:
        for path, digest in stage(args.fixture, args.new_stage_directory).items():
            print(f"{digest}  {path}")
    except (OSError, ValueError, SyntaxError) as err:
        p.error(str(err))


if __name__ == "__main__":
    main()
