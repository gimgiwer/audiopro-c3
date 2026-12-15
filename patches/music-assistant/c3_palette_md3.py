"""Private, cache-first MD3 colors on the existing authenticated C3 palette feed."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
from collections import OrderedDict
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    import c3_material_vibrant as vibrant
    import c3_palette_push as push
    import c3_status_lms as status_lms

    from tools import c3_art_palette as art
else:
    sibling = f"{__package__}." if __package__ else ""
    vibrant = import_module(sibling + "c3_material_vibrant")
    push = import_module(sibling + "c3_palette_push")
    if __package__:
        art = import_module(sibling + "c3_art_palette")
    else:
        from tools import c3_art_palette as art

SELECTOR = ".c3-palette-md3"
OPT_IN = b"md3-vibrant-2025\n"
CACHE_LIMIT = 16
FETCH_TIMEOUT = 4
FETCH_CHUNK = 32 * 1024
ALGORITHM = b"c3-md3-vibrant-2025-dark-phone-c0-v1"
THUMB_NAME = re.compile(r"[0-9a-f]{64}_512_v2\.jpg", re.ASCII)
_READER_FLAGS = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK

# MA runs its providers on one event loop. Share one slot across reloads
# rather than cancel a native CPU worker which cannot be stopped mid-call.
_worker_slot: asyncio.Lock | None = None
_worker_loop: asyncio.AbstractEventLoop | None = None


def _slot() -> asyncio.Lock:
    global _worker_loop, _worker_slot
    loop = asyncio.get_running_loop()
    if _worker_loop is not loop or _worker_slot is None:
        _worker_loop, _worker_slot = loop, asyncio.Lock()
    return _worker_slot


def _mode(root: Path) -> bool:
    # Parent policy is the same as the existing pair and status files, but
    # MD3 has no independent credential and cannot change the paired player.
    if not root.is_absolute():
        raise ValueError("Invalid MD3 storage")
    fd = os.open(root, _READER_FLAGS | os.O_DIRECTORY)
    try:
        meta = os.fstat(fd)
        if meta.st_uid != os.geteuid() or meta.st_mode & 0o022:
            raise ValueError("Invalid MD3 storage")
        try:
            key = os.open(SELECTOR, _READER_FLAGS, dir_fd=fd)
        except FileNotFoundError:
            return False
        with os.fdopen(key, "rb") as file:
            st = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or stat.S_IMODE(st.st_mode) != 0o600
                or st.st_uid != os.geteuid()
                or st.st_nlink != 1
                or st.st_size != len(OPT_IN)
                or file.read(len(OPT_IN) + 1) != OPT_IN
            ):
                raise ValueError("Invalid MD3 selector")
            current = os.stat(SELECTOR, dir_fd=fd, follow_symlinks=False)
            if (st.st_dev, st.st_ino, st.st_ctime_ns) != (
                current.st_dev,
                current.st_ino,
                current.st_ctime_ns,
            ):
                raise ValueError("Changed MD3 selector")
    finally:
        os.close(fd)
    return True


def _disk_thumb(directory: Path, name: str) -> bytes | None:
    if not directory.is_absolute() or THUMB_NAME.fullmatch(name) is None:
        return None
    try:
        fd = os.open(directory, _READER_FLAGS | os.O_DIRECTORY)
        try:
            src = os.open(name, _READER_FLAGS, dir_fd=fd)
            with os.fdopen(src, "rb") as file:
                st = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_uid != os.geteuid()
                    or st.st_mode & 0o022
                    or st.st_nlink != 1
                    or not 0 < st.st_size <= vibrant.MAX_BYTES
                ):
                    return None
                data = file.read(vibrant.MAX_BYTES + 1)
                now = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if len(data) != st.st_size or (
                    st.st_dev,
                    st.st_ino,
                    st.st_ctime_ns,
                ) != (now.st_dev, now.st_ino, now.st_ctime_ns):
                    return None
                return data
        finally:
            os.close(fd)
    except OSError:
        return None


@dataclass(frozen=True, slots=True, repr=False)
class Artwork:
    generation: bytes
    image: bytes
    name: str
    native_ready: bool
    url: str

    @property
    def identity(self) -> tuple[bytes, bytes]:
        return self.generation, self.image


@dataclass(frozen=True, slots=True, repr=False)
class Work:
    connection: push.Connection
    epoch: int
    cover: Artwork


def cached_cover(player: Any, players: Any, queues: Any, thumb: Any) -> Artwork | None:
    current = art.capture_current(player, players, queues)
    media = player.state.current_media
    if (
        current is None
        or not current.immutable
        or media is None
        or not isinstance(media.image_url, str)
        or art.SPOTIFY_COVER.fullmatch(media.image_url) is None
    ):
        return None
    # This is the exact key already used by native get_palette_for_url's
    # built-in 512px thumbnail (including alpha-preserving PNG in a .jpg slot).
    name = thumb._thumb_cache_filename(
        thumb.create_thumb_hash("builtin", media.image_url), 512, "JPEG", False
    )
    if THUMB_NAME.fullmatch(name) is None:
        return None
    return Artwork(
        current.generation,
        current.image,
        name,
        current.palette is not None,
        media.image_url,
    )


async def _read_current_cdn(url: str, current: Callable[[], bool]) -> bytes | None:
    """One bounded read of the already-authorized cover; never inherit MA auth."""
    if (
        art.SPOTIFY_COVER.fullmatch(url) is None
        or not current()
        or version("aiohttp") != "3.14.4"
    ):
        return None
    from aiohttp import ClientSession, ClientTimeout, DummyCookieJar

    async with (
        asyncio.timeout(FETCH_TIMEOUT),
        ClientSession(
            cookie_jar=DummyCookieJar(),
            trust_env=False,
            auto_decompress=False,
            timeout=ClientTimeout(total=FETCH_TIMEOUT, connect=2, sock_read=2),
            headers={
                "Accept-Encoding": "identity",
                "User-Agent": "Music Assistant C3 artwork",
            },
        ) as client,
    ):
        # MA 2.10.16 pins aiohttp 3.14.4. Disable even its internal idempotent
        # retry; there is no second request if this one failed or disconnected.
        client._retry_connection = False
        async with client.get(url, allow_redirects=False, ssl=True) as response:
            if (
                response.status != 200
                or response.headers.get("Content-Encoding", "identity").lower()
                != "identity"
                or response.content_length is not None
                and not 0 < response.content_length <= vibrant.MAX_BYTES
                or not current()
            ):
                return None
            body = bytearray()
            async for chunk in response.content.iter_chunked(FETCH_CHUNK):
                if not current() or len(body) + len(chunk) > vibrant.MAX_BYTES:
                    return None
                body.extend(chunk)
            return bytes(body) if body and current() else None


def _as_native_thumb(data: bytes, has_alpha: Callable[[Any], bool]) -> bytes | None:
    """Mirror MA's alpha-preserving 512 thumbnail convention after size gates."""
    from PIL import Image

    if not 0 < len(data) <= vibrant.MAX_BYTES:
        return None
    with Image.open(BytesIO(data), formats=vibrant.FORMATS) as image:
        width, height = image.size
        if (
            not 0 < width <= vibrant.MAX_DIMENSION
            or not 0 < height <= vibrant.MAX_DIMENSION
            or width * height > vibrant.MAX_PIXELS
            or getattr(image, "n_frames", 1) != 1
        ):
            return None
        image.thumbnail((512, 512), Image.Resampling.LANCZOS)
        with BytesIO() as output:
            if has_alpha(image):
                image.convert("RGBA").save(output, "PNG", optimize=False)
            else:
                image.convert("RGB").save(output, "JPEG", quality=95, optimize=False)
            return output.getvalue() if output.tell() <= vibrant.MAX_BYTES else None


def _backend_ready() -> bool:
    try:
        return _vendor().prove_vibrant(vibrant)
    except Exception:  # noqa: BLE001 - optional backend never blocks audio startup
        return False


def _vendor() -> Any:
    return import_module((f"{__package__}." if __package__ else "") + "c3_md3_vendor")


class MaterialFeed(push.PalettePush):
    def __init__(
        self,
        status: status_lms.StatusCLI,
        pair: Any,
        route: Any,
        *,
        backend_ready: bool,
        thumb: Any,
        extract: Callable[[bytes | None], Any] = vibrant.vibrant_from_artwork,
    ) -> None:
        super().__init__(status, pair, route)
        self._backend_ready = backend_ready
        self._thumb = thumb
        self._extract = extract
        self._wanted: Work | None = None
        self._attempted: Work | None = None
        self._job: asyncio.Task | None = None
        self._fetch: asyncio.Task[bytes | None] | None = None
        self._epoch = 0
        self._rgb: art.PALETTE | None = None
        self._results: OrderedDict[bytes, art.PALETTE | None] = OrderedDict()
        self._warm: OrderedDict[tuple[bytes, bytes], art.PALETTE | None] = OrderedDict()

    def _cover(self, player: Any) -> Artwork | None:
        if not self._backend_ready or not self._playing(player):
            return None
        mass = self.status.provider.mass
        return cached_cover(player, mass.players, mass.player_queues, self._thumb)

    def _snapshot(self, c: push.Connection) -> None:
        c.pending = None
        player = self._authorized(c)
        if player is None:
            return
        try:
            cover = self._cover(player)
        except Exception:  # noqa: BLE001 - no album identity in optional errors
            cover = None
        if cover is None:
            self._invalidate()
            self._full(c, push.legacy.CLEAR)
            return
        prior = self._wanted
        if (
            prior is None
            or prior.connection is not c
            or prior.cover.identity != cover.identity
        ):
            self._invalidate()
            self._full(c, push.legacy.CLEAR)
            if self.active is not c:
                return
        self._wanted = Work(c, self._epoch, cover)
        if self._rgb is not None:
            self._full(c, push.legacy._payload(self._rgb))
        elif self._attempted != self._wanted and self._job is None:
            self._job = asyncio.create_task(self._work())

    def _invalidate(self) -> None:
        if self._fetch is not None:
            self._fetch.cancel()  # Network I/O is cancellable; native CPU work isn't.
        self._epoch += 1
        self._wanted = self._attempted = None
        self._rgb = None

    def _forget(self, c: push.Connection) -> None:
        if self.active is c:
            self._invalidate()
        super()._forget(c)

    def _still_current(self, work: Work) -> bool:
        wanted = self._wanted
        if (
            wanted is None
            or wanted.epoch != work.epoch
            or wanted.connection is not work.connection
        ):
            return False
        player = self._authorized(work.connection)
        if player is None:
            return False
        try:
            current = self._cover(player)
        except Exception:  # noqa: BLE001 - stale or malformed artwork clears
            return False
        return current is not None and current.identity == work.cover.identity

    def _roles(self, data: bytes) -> art.PALETTE | None:
        identity = hashlib.sha256(ALGORITHM + b"\0")
        identity.update(data)
        digest = identity.digest()
        if digest in self._results:
            self._results.move_to_end(digest)
            return self._results[digest]
        colors = art.led_roles(self._extract(data))
        self._results[digest] = colors
        if len(self._results) > CACHE_LIMIT:
            self._results.popitem(last=False)
        return colors

    async def _warm_missing(self, work: Work) -> art.PALETTE | None:
        # A cold native palette job already owns fetching; on its ready event,
        # a true SQLite-only hit with no bytes may run this single fallback.
        if not work.cover.native_ready or not self._still_current(work):
            return None
        key = work.cover.identity
        if key in self._warm:
            self._warm.move_to_end(key)
            return self._warm[key]
        self._warm[key] = None  # Reserve failure, cancellation and pending equally.
        if len(self._warm) > CACHE_LIMIT:
            self._warm.popitem(last=False)
        request = asyncio.create_task(
            _read_current_cdn(work.cover.url, lambda: self._still_current(work))
        )
        self._fetch = request
        try:
            data = await request
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if parent is not None and parent.cancelling():
                raise
            return None
        finally:
            self._fetch = None
        if data is None or not self._still_current(work):
            return None
        colors = await asyncio.to_thread(self._from_source, data)
        if self._still_current(work):
            self._warm[key] = colors
            return colors
        return None

    def _from_source(self, data: bytes) -> art.PALETTE | None:
        thumb = _as_native_thumb(data, self._thumb._has_alpha)
        return self._roles(thumb) if thumb is not None else None

    async def _work(self) -> None:
        try:
            async with _slot():
                while (work := self._wanted) is not None and self._attempted != work:
                    self._attempted = work
                    if not self._still_current(work):
                        continue
                    mass = self.status.provider.mass
                    try:
                        data = self._thumb._get_from_memory_cache(work.cover.name)
                        if data is None:
                            data = await asyncio.to_thread(
                                _disk_thumb,
                                Path(mass.cache_path) / "thumbnails",
                                work.cover.name,
                            )
                        if not self._still_current(work):
                            continue
                        if data is None:
                            if not work.cover.native_ready:
                                # Native readiness can arrive during the disk
                                # await. Do not mark the newer ready work as
                                # attempted without warming that generation.
                                continue
                            colors = await self._warm_missing(work)
                        elif type(data) is bytes and 0 < len(data) <= vibrant.MAX_BYTES:
                            colors = await asyncio.to_thread(self._roles, data)
                        else:
                            continue
                    except Exception:  # noqa: BLE001 - optional pure transform only
                        colors = None  # No private file, cache key, or cover in logs.
                    if self._still_current(work):
                        self._rgb = colors
                        # Mark current readiness as handled: an intervening native
                        # cover-ready event for the same bytes does not start twice.
                        self._attempted = self._wanted
                        self._full(work.connection, push.legacy._payload(colors))
        finally:
            self._job = None


def configure(
    status: status_lms.StatusCLI | None, route_factory: Callable[[str], Any]
) -> push.PalettePush | None:
    if status is None:
        return None
    provider = status.provider
    try:
        if not _mode(Path(provider.mass.storage_path)):
            # Completely unchanged MMCQ route with no opt-in.
            return push.configure(status, route_factory)
        thumb = import_module("music_assistant.helpers.images")
        vendor = _vendor()
        md3_ready = vendor.activate(
            Path(provider.mass.storage_path) / vendor.DIR, _backend_ready
        )
    except (ImportError, OSError, ValueError):
        thumb = None
        md3_ready = (
            False  # Explicit malformed opt-in must not suggest MD3 via old colors.
        )
    if not md3_ready:
        provider.logger.warning(
            "Optional C3 Material Vibrant unavailable: palette remains clear"
        )
    try:
        pair = push.legacy._Pairing.load(provider.mass.storage_path)
    except (OSError, ValueError):
        return None
    if pair.target.hex(":") != status.target:
        return None
    configured = MaterialFeed(
        status,
        pair,
        route_factory(status.target),
        backend_ready=md3_ready,
        thumb=thumb,
    )
    configured.attach()
    if md3_ready:
        provider.logger.info(
            "Optional C3 Material Vibrant 2025 dark/phone palette enabled"
        )
    return configured
