"""Pure C3 adapter for Music Assistant's existing now-playing MMCQ palette."""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from typing import Any

RGB = tuple[int, int, int]
PALETTE = tuple[RGB, RGB, RGB]
BASE_PEAK, BASE_Y = 56, 0.0035
FOREGROUND_PEAK, FOREGROUND_Y = 176, 0.20
ACCENT_PEAK, ACCENT_Y = 144, 0.10
MIN_CONTRAST = 4.5
MAX_ARTWORK_KEYS = 32
SPOTIFY_COVER = re.compile(r"https://i\.scdn\.co/image/[a-fA-F0-9]{40}")
SPOTIFY_ITEM = re.compile(r"spotify:(?:track|episode):[A-Za-z0-9]{22}")


def rgb(value: Any) -> RGB | None:
    if (
        isinstance(value, (tuple, list))
        and len(value) == 3
        and all(type(v) is int and 0 <= v <= 255 for v in value)
    ):
        return value[0], value[1], value[2]
    return None


def _linear(channel: int) -> float:
    v = channel / 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _encoded_floor(v: float) -> int:
    s = 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    return max(0, min(255, int(s * 255 + 1e-10)))


def luminance(color: RGB) -> float:
    r, g, b = map(_linear, color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: RGB, b: RGB) -> float:
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def _cap(color: RGB, peak: int, maximum_y: float) -> RGB:
    channels = tuple(map(_linear, color))
    y = luminance(color)
    scale = min(
        1.0,
        _linear(peak) / max(channels) if max(channels) else 1.0,
        maximum_y / y if y else 1.0,
    )
    r, g, b = (_encoded_floor(channel * scale) for channel in channels)
    return r, g, b


def led_roles(palette: Any) -> PALETTE | None:
    """Rescale existing sRGB roles. Colors are LED inputs, not final power caps."""
    primary = rgb(getattr(palette, "primary", None))
    if primary is None:
        return None
    bg_seed = rgb(getattr(palette, "background_dark", None)) or primary
    fg_seed = rgb(getattr(palette, "on_dark", None)) or primary
    accent_seed = rgb(getattr(palette, "accent", None)) or primary
    base = _cap(bg_seed, BASE_PEAK, BASE_Y)
    accent = _cap(accent_seed, ACCENT_PEAK, ACCENT_Y)
    highlight = _cap(fg_seed, FOREGROUND_PEAK, FOREGROUND_Y)
    if contrast(base, highlight) < MIN_CONTRAST:
        # Keep as much hue as the contrast/cap budget allows. Mix toward a
        # low-glare neutral in linear light rather than clipping sRGB channels.
        seed = tuple(map(_linear, highlight))
        neutral = _linear(123)
        for step in range(1, 21):
            factor = step / 20
            r, g, b = (
                _encoded_floor(channel + (neutral - channel) * factor)
                for channel in seed
            )
            candidate = _cap((r, g, b), FOREGROUND_PEAK, FOREGROUND_Y)
            if contrast(base, candidate) >= MIN_CONTRAST:
                highlight = candidate
                break
        else:
            highlight = (123, 123, 123)
    return base, highlight, accent


def _key(*parts: str) -> bytes:
    result = hashlib.sha256()
    for part in parts:
        data = part.encode("utf-8", errors="surrogatepass")
        result.update(len(data).to_bytes(4, "big"))
        result.update(data)
    return result.digest()


def _reference(value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        return None
    if value.startswith("data:") or any(ord(char) < 32 for char in value):
        return None
    return value


class Artwork(NamedTuple):
    generation: bytes
    image: bytes
    immutable: bool
    palette: Any


def capture_current(player: Any, players: Any, queues: Any) -> Artwork | None:
    """Snapshot exact MA 2.10.16 state in its event loop without I/O or awaits."""
    state = player.state
    media = state.current_media
    if (
        not state.available
        or state.playback_state != "playing"
        or state.synced_to
        or state.active_group
        or state.type == "protocol"
        or any(member != player.player_id for member in state.group_members)
        or media is None
        or media.source_id != player.player_id
    ):
        return None
    image = _reference(media.image_url)
    if image is None:
        return None
    if session := players.get_audio_source_session(player.player_id):
        # The public current_media.uri is the source URI, not the current
        # Spotify track. A source may show its logo when track artwork is missing.
        metadata = session.stream_metadata
        if metadata is None:
            return None
        track = _reference(metadata.uri)
        session_id = _reference(session.playback_session_id)
        if (
            session.player_id != player.player_id
            or not session.stream_metadata_reported
            or not session.stream_session_id
            or not track
            or not session_id
            or metadata.image_url != image
            or media.queue_session_id != session_id
        ):
            return None
        generation = _key("source", session_id, track)
        immutable = bool(
            SPOTIFY_ITEM.fullmatch(track) and SPOTIFY_COVER.fullmatch(image)
        )
    else:
        if media.media_type == "audio_source":
            return None  # Source detached before the old player-state snapshot cleared.
        queue = players.get_active_queue(player)
        if queue is None or not queue.active or queue.queue_id != player.player_id:
            return None
        data = queues.queue_data_or_none(queue.queue_id)
        item = queue.current_item
        if data is None or not data.session_id or item is None:
            return None
        item_id = _reference(item.queue_item_id)
        if not item_id or item_id != media.queue_item_id:
            return None
        if item.media_type == "radio":
            # Never mistake a station logo for the current song's cover.
            metadata = (
                item.streamdetails.stream_metadata if item.streamdetails else None
            )
            if metadata is None:
                return None
            track = _reference(metadata.uri)
            if not track or metadata.image_url != image:
                return None
        else:
            track = ""
        generation = _key("queue", data.session_id, item_id, track)
        immutable = bool(SPOTIFY_COVER.fullmatch(image))
    return Artwork(generation, _key(image), immutable, media.palette)


@dataclass(frozen=True, slots=True)
class PaletteUpdate:
    colors: PALETTE | None

    def wire(self) -> dict[str, int | list[str] | None]:
        return {
            "version": 1,
            "colors": ["#{:02X}{:02X}{:02X}".format(*value) for value in self.colors]
            if self.colors is not None
            else None,
        }


class PaletteRoute:
    """Re-read the selected player's authoritative snapshot; no callbacks here touch audio."""

    def __init__(self, player_id: str) -> None:
        if not player_id:
            raise ValueError("An explicit direct MA player ID is required")
        self._player_id = player_id
        self._last: PaletteUpdate | None = None
        self._current: Artwork | None = None
        self._image_owners: OrderedDict[bytes, bytes] = OrderedDict()

    def observe(
        self, event_player_id: str, players: Any, queues: Any
    ) -> PaletteUpdate | None:
        # Stale event payloads are never accepted; a late wake only re-reads now.
        if event_player_id != self._player_id:
            return None
        player = players.get_player(self._player_id)
        artwork = (
            capture_current(player, players, queues) if player is not None else None
        )
        previous = self._current
        self._current = artwork
        if (
            previous is not None
            and artwork is not None
            and previous.generation == artwork.generation
            and previous.image == artwork.image
            and previous.palette is artwork.palette
        ):
            return None
        colors = None
        if artwork:
            owner = self._image_owners.get(artwork.image)
            if owner is not None:
                self._image_owners.move_to_end(artwork.image)
            else:
                # Reserve the alias even before the palette arrives; otherwise
                # a late first result could slip onto the next generation.
                self._image_owners[artwork.image] = artwork.generation
                if len(self._image_owners) > MAX_ARTWORK_KEYS:
                    self._image_owners.popitem(last=False)
            # MA's provider/path cache doesn't prove a generic alias changed
            # content. Do not emit it on a later generation unless the URL is
            # an immutable artwork reference.
            if artwork.immutable or owner is None or owner == artwork.generation:
                colors = led_roles(artwork.palette)
        return self._publish(colors)

    def snapshot(self, players: Any, queues: Any) -> PALETTE | None:
        """Return the selected live colors even on an unchanged, verified poll."""
        self.observe(self._player_id, players, queues)
        return self._last.colors if self._last is not None else None

    def clear(self) -> PaletteUpdate | None:
        """Publish a clear on detach/disconnect, retaining bounded alias history."""
        self._current = None
        return self._publish(None)

    def _publish(self, colors: PALETTE | None) -> PaletteUpdate | None:
        next_update = PaletteUpdate(colors)
        if next_update == self._last:
            return None
        self._last = next_update
        return next_update
