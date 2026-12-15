"""Render the optional C3 palette provider into a new offline staging directory."""

from __future__ import annotations

import argparse
from pathlib import Path

import c3_preset_install as preset_install
import c3_volume as volume

PKG = volume.SLIM.parent
HOOK = """        if telnet_port and os.environ.get("C3_PALETTE_KEY_FILE"):
            try:
                from .c3_art_palette import PaletteRoute
                from .c3_palette_lms import configure

                configure(self, self.slimproto.cli, SqueezelitePlayer, PaletteRoute)
            except Exception:
                # This optional extension must not prevent ordinary audio startup.
                self.logger.warning("Optional C3 palette disabled: hook unavailable")
"""
START = "            control_port=control_port,\n        )\n"
AFTER_VOLUME = "        self.slimproto.cli.command_handler = self._handle_c3_mixer\n"


def render_provider(
    current: bytes, stock: bytes | None = None, volume_target: str | None = None
) -> bytes:
    """Keep installed v2 volume handler bytes and order; refuse unknown sources."""
    digest = volume.digest(current)
    if digest == volume.STOCK[volume.SLIM]:
        anchor = START
    elif digest == volume.CANDIDATE[volume.SLIM] or (
        stock is not None
        and volume_target is not None
        and current == (preset_install.target_volume(volume.SLIM, stock, volume_target))
    ):
        anchor = AFTER_VOLUME
    else:
        raise ValueError("unrecognized Squeezelite provider; no palette stage rendered")
    text = volume.replace(
        current.decode(), "import logging\n", "import logging\nimport os\n"
    )
    return volume.replace(text, anchor, anchor + HOOK).encode()


def stage(
    fixture: Path,
    destination: Path,
    stock_fixture: Path | None = None,
    volume_target: str | None = None,
) -> dict[Path, str]:
    """Read fixtures, compile the three outputs, create only a fresh directory."""
    if (stock_fixture is None) != (volume_target is None):
        raise ValueError(
            "volume target verification requires both stock fixture and target"
        )
    if (
        volume.digest(volume.read_regular(fixture / volume.CLI))
        != volume.STOCK[volume.CLI]
    ):
        raise ValueError("unrecognized aioslimproto CLI; no palette stage rendered")
    here = Path(__file__).resolve().parent
    source = {
        volume.SLIM: render_provider(
            volume.read_regular(fixture / volume.SLIM),
            volume.read_regular(stock_fixture / volume.SLIM) if stock_fixture else None,
            volume_target,
        ),
        PKG / "c3_palette_lms.py": (here / "c3_palette_lms.py").read_bytes(),
        PKG / "c3_art_palette.py": (
            here.parent.parent / "tools" / "c3_art_palette.py"
        ).read_bytes(),
    }
    for path, content in source.items():
        compile(content, str(path), "exec")
    destination.mkdir(mode=0o700)
    for path, content in source.items():
        output = destination / path
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as fp:
            fp.write(content)
    return {path: volume.digest(content) for path, content in source.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("new_stage_dir", type=Path)
    parser.add_argument("--stock-fixture", type=Path)
    parser.add_argument("--volume-target")
    args = parser.parse_args()
    try:
        for path, digest in stage(
            args.fixture, args.new_stage_dir, args.stock_fixture, args.volume_target
        ).items():
            print(f"{digest}  {path}")
    except (OSError, ValueError, SyntaxError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
