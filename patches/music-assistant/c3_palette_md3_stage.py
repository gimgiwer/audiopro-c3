"""Render inactive C3 Material Vibrant over the exact palette-v2 MA source."""

from __future__ import annotations

import argparse
from pathlib import Path

import c3_palette_push_install as palette_v2
import c3_palette_push_stage as palette_stage
import c3_volume as volume

PROVIDER = palette_v2.PROVIDER
MD3 = PROVIDER.with_name("c3_palette_md3.py")
VENDOR = PROVIDER.with_name("c3_md3_vendor.py")
EXTRACTOR = PROVIDER.with_name("c3_material_vibrant.py")
EXTRACTOR_SHA = "4c2438223520db9309c5b9fef24bf2ed444a9f0b4faa6b7d8352c66f247ba692"
IMAGE_MODEL = Path("music_assistant/helpers/images.py")
REQUIRED = {
    **palette_stage.REQUIRED,
    **palette_v2.STAGE,
    IMAGE_MODEL: "01af438b43b097a681e6bab3176b2f7139490dedb53acf12640488e53e1151e4",
    IMAGE_MODEL.with_name(
        "colors.py"
    ): "230c0d9a3e8c591cb00a8c43d665c6c6791f1fc1319a6ff53edba9537eb21b1e",
}
OLD = "                from .c3_palette_push import configure as configure_c3_palette_push\n"
NEW = "                from .c3_palette_md3 import configure as configure_c3_palette_push\n"


def stage(fixture: Path, destination: Path) -> dict[Path, str]:
    blobs = {}
    for rel, expected in REQUIRED.items():
        data = volume.read_regular(fixture / rel)
        if volume.digest(data) != expected:
            raise ValueError(f"Unverified MD3 base: {rel.name}")
        if rel == PROVIDER:
            blobs[rel] = volume.replace(data.decode(), OLD, NEW).encode()
    here = Path(__file__).parent
    for helper in (MD3, EXTRACTOR, VENDOR):
        data = volume.read_regular(here / helper.name)
        if helper == EXTRACTOR and volume.digest(data) != EXTRACTOR_SHA:
            raise ValueError(
                "Material Vibrant extractor does not match the reviewed pin"
            )
        blobs[helper] = data
    for rel, data in blobs.items():
        compile(data, str(rel), "exec")
    if any(
        (fixture / rel).exists() or (fixture / rel).is_symlink()
        for rel in (MD3, EXTRACTOR, VENDOR)
    ):
        raise ValueError(
            "Expected unmodified palette-v2 fixture, not an earlier MD3 stage"
        )
    destination.mkdir(mode=0o700)
    for rel, data in blobs.items():
        path = destination / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
    return {path: volume.digest(data) for path, data in blobs.items()}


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
