"""Render the optional C3 palette provider into a new offline staging directory."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import c3_preset_install as preset_install
import c3_transport as transport
import c3_volume as volume

PKG = volume.SLIM.parent
HELPERS = (PKG / "c3_palette_lms.py", PKG / "c3_art_palette.py")
DEPLOYED_C3_BASELINE = {
    volume.CLI: volume.STOCK[volume.CLI],
    volume.TRANSPORT: volume.TRANSPORT_HASH,
    volume.TRANSPORT.with_name("player.py.c3-backup"): transport.STOCK,
    **volume.CANDIDATE,
    **{
        path.with_name(path.name + volume.BACKUP_SUFFIX): volume.STOCK[path]
        for path in volume.CANDIDATE
    },
}
HOOK = """        if telnet_port:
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
    return volume.replace(current.decode(), anchor, anchor + HOOK).encode()


def check_deployed_baseline(fixture: Path) -> None:
    """Verify exact live-shape companion and rollback bytes; read only."""
    for path, digest in DEPLOYED_C3_BASELINE.items():
        if volume.digest(volume.read_regular(fixture / path)) != digest:
            raise ValueError(f"unrecognized deployed C3 baseline: {path}")
    if any(os.path.lexists(fixture / path) for path in HELPERS):
        raise ValueError(
            "palette helper already present; expected clean deployed baseline"
        )


def stage(
    fixture: Path,
    destination: Path,
    stock_fixture: Path | None = None,
    volume_target: str | None = None,
    *,
    deployed_c3_baseline: bool = False,
) -> dict[Path, str]:
    """Read fixtures, compile the three outputs, create only a fresh directory."""
    if (stock_fixture is None) != (volume_target is None):
        raise ValueError(
            "volume target verification requires both stock fixture and target"
        )
    if deployed_c3_baseline:
        if stock_fixture is not None:
            raise ValueError(
                "strict deployed C3 baseline cannot use a custom volume target"
            )
        check_deployed_baseline(fixture)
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
        HELPERS[0]: (here / HELPERS[0].name).read_bytes(),
        HELPERS[1]: (here.parent.parent / "tools" / "c3_art_palette.py").read_bytes(),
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
    parser.add_argument("--expect-deployed-c3-baseline", action="store_true")
    args = parser.parse_args()
    try:
        for path, digest in stage(
            args.fixture,
            args.new_stage_dir,
            args.stock_fixture,
            args.volume_target,
            deployed_c3_baseline=args.expect_deployed_c3_baseline,
        ).items():
            print(f"{digest}  {path}")
    except (OSError, ValueError, SyntaxError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
