"""Local Material Design 3 Vibrant extraction from an already-authorized cover.

This pure adapter never fetches a URI or opens a path. Run it off MA's event
loop, at most one latest-generation job, then revalidate ownership before use.
The resulting roles are sRGB design tokens, not LED brightness/power bounds.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib.metadata import version
from io import BytesIO
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable

RGB = tuple[int, int, int]
DEPENDENCY = "materialyoucolor"
DEPENDENCY_VERSION = "3.1.0"
SPEC = "2025"
PLATFORM = "phone"
MAX_BYTES = 2 * 1024 * 1024
MAX_DIMENSION = 2048
MAX_PIXELS = 4 * 1024 * 1024
SAMPLE_EDGE = 64
QUANTIZE_COLORS = 32
MIN_ALPHA = 128
FORMATS = ("JPEG", "PNG", "WEBP")


@dataclass(frozen=True, slots=True)
class VibrantRoles:
    """Raw MD3 tokens plus the input ARGB seed; send only capped RGBs locally."""

    seed: int
    surface: RGB
    primary: RGB
    tertiary: RGB

    @property
    def background_dark(self) -> RGB:
        """Adapter for the pre-existing C3 LED cap function, not an MD3 alias."""
        return self.surface

    @property
    def on_dark(self) -> RGB:
        """Use chromatic primary as visual foreground, not for rendering text."""
        return self.primary

    @property
    def accent(self) -> RGB:
        return self.tertiary


class _Backend(NamedTuple):
    quantize: Callable[..., dict[int, int]]
    score: Callable[..., list[int]]
    roles: Callable[[int], VibrantRoles]


@cache
def _backend() -> _Backend:
    # Validate in the isolated installer before any provider hook is changed.
    if version(DEPENDENCY) != DEPENDENCY_VERSION:
        raise ImportError("Unexpected MD3 color backend version")

    from materialyoucolor.dynamiccolor.material_dynamic_colors import (
        MaterialDynamicColors,
    )
    from materialyoucolor.hct.hct import Hct
    from materialyoucolor.quantize import QuantizeCelebi
    from materialyoucolor.scheme.scheme_vibrant import SchemeVibrant
    from materialyoucolor.score.score import Score

    def roles(seed: int) -> VibrantRoles:
        colors = MaterialDynamicColors()
        scheme = SchemeVibrant(
            Hct.from_int(seed),
            is_dark=True,
            contrast_level=0.0,
            spec_version=SPEC,
            platform=PLATFORM,
        )
        return VibrantRoles(
            seed,
            _rgb(colors.surface.get_argb(scheme)),
            _rgb(colors.primary.get_argb(scheme)),
            _rgb(colors.tertiary.get_argb(scheme)),
        )

    return _Backend(QuantizeCelebi, Score.score, roles)


def _rgb(argb: int) -> RGB:
    return (argb >> 16 & 0xFF, argb >> 8 & 0xFF, argb & 0xFF)


def roles_for_seed(seed: int) -> VibrantRoles:
    """Return exact dark 2025 Vibrant surface/primary/tertiary for opaque sRGB."""
    if type(seed) is not int or not 0xFF000000 <= seed <= 0xFFFFFFFF:
        raise ValueError("An opaque sRGB ARGB seed is required")
    return _backend().roles(seed)


def _sample(source: bytes) -> list[int]:
    from PIL import Image

    # Pillow reads the header before pixel load; restrict to the chosen raster
    # parsers. Keep alpha until after BOX resampling to exclude invisible RGB.
    try:
        with Image.open(BytesIO(source), formats=FORMATS) as image:
            width, height = image.size
            if (
                not 0 < width <= MAX_DIMENSION
                or not 0 < height <= MAX_DIMENSION
                or width * height > MAX_PIXELS
                or getattr(image, "n_frames", 1) != 1
            ):
                return []
            pixels = image.convert("RGBA")
            pixels.thumbnail((SAMPLE_EDGE, SAMPLE_EDGE), Image.Resampling.BOX)
            return [
                0xFF000000 | red << 16 | green << 8 | blue
                for red, green, blue, alpha in pixels.get_flattened_data()
                if alpha >= MIN_ALPHA
            ]
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        return []


def vibrant_from_artwork(source: bytes | None) -> VibrantRoles | None:
    """Decode bounded image bytes; missing/unsupported/neutral artwork clears.

    Input is interpreted as sRGB after Pillow mode conversion; no embedded
    profiles, orientation metadata, network, or filesystem are consulted.
    """
    if type(source) is not bytes or not 0 < len(source) <= MAX_BYTES:
        return None
    try:
        # Distinguish broken/unavailable backend from an invalid image in the
        # installer (roles_for_seed). Runtime palette output fails closed.
        backend = _backend()
        pixels = _sample(source)
    except (ImportError, OSError, SyntaxError, ValueError):
        return None
    if not pixels:
        return None
    # Canonical ordering for otherwise equal seed scores. Do not select Google's
    # blue fallback when there was no usable hue in the actual cover.
    population = dict(sorted(backend.quantize(pixels, QUANTIZE_COLORS).items()))
    seed = backend.score(population, desired=1, fallback_color_argb=0, filter=True)[0]
    return backend.roles(seed) if seed else None
