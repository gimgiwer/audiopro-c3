"""Render an offline palette-push candidate over the exact C3 status server."""

from __future__ import annotations

import argparse
from pathlib import Path

import c3_palette_install
import c3_palette_stage
import c3_status_install
import c3_status_stage
import c3_volume

PROVIDER = c3_volume.SLIM
HELPER = PROVIDER.with_name("c3_palette_push.py")
REQUIRED = {
    c3_volume.CLI: c3_volume.STOCK[c3_volume.CLI],
    **c3_status_install.STAGE,
    **{p: c3_palette_install.CANDIDATE[p] for p in c3_palette_stage.HELPERS},
}
START = '                self.logger.warning("Optional C3 status disabled: hook unavailable")\n'
HOOK = """        if getattr(self, "_c3_status_cli", None) is not None:
            try:
                from .c3_art_palette import PaletteRoute
                from .c3_palette_push import configure as configure_c3_palette_push

                self._c3_palette_push = configure_c3_palette_push(self._c3_status_cli, PaletteRoute)
            except Exception:
                self.logger.warning("Optional C3 palette push disabled: hook unavailable")
"""
UNHOOK = """        if (c3_push := getattr(self, "_c3_palette_push", None)) is not None:
            c3_push.close()
            self._c3_palette_push = None
"""


def render(fixture: Path) -> bytes:
    source = {}
    for path, digest in REQUIRED.items():
        blob = c3_volume.read_regular(fixture / path)
        if c3_volume.digest(blob) != digest:
            raise ValueError(f"Unrecognized palette-push source: {path.name}")
        source[path] = blob
    current = c3_volume.replace(source[PROVIDER].decode(), START, START + HOOK)
    anchor = c3_status_stage.UNHOOK
    return c3_volume.replace(current, anchor, UNHOOK + anchor).encode()


def stage(fixture: Path, destination: Path) -> dict[Path, str]:
    blobs = {
        PROVIDER: render(fixture),
        HELPER: Path(__file__).with_name(HELPER.name).read_bytes(),
    }
    for path, data in blobs.items():
        compile(data, str(path), "exec")
    destination.mkdir(mode=0o700)
    for path, data in blobs.items():
        dest = destination / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as fp:
            fp.write(data)
    return {path: c3_volume.digest(data) for path, data in blobs.items()}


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
