"""Photos and sheets, fetched from Drive for the pages (spec decision 8).

Served through this service rather than as Drive links, so every view passes
the same role check as everything else and no operator needs Drive access of
their own.

Fetched bytes are kept in a small in-memory cache, keyed by the file's
content marker (md5 for photos, the recorded hash for sheets). A replaced
photo has a new marker, so it can never be served from the cache in its old
form; the cache only ever saves a trip, never answers wrongly.
"""

from __future__ import annotations

import io
import threading
from collections import OrderedDict

# Longest edge, in pixels. Thumbnails for the filmstrip; "full" is enough to
# read paint marks at 3x zoom without shipping a 12-megapixel original.
SIZES = {"thumb": 360, "full": 2400}
CACHE_BYTES = 192 * 1024 * 1024


class ByteCache:
    """Least-recently-used, bounded by total size. Safe across threads."""

    def __init__(self, limit: int = CACHE_BYTES):
        self._limit = limit
        self._items: OrderedDict = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key, value: bytes) -> None:
        if len(value) > self._limit:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._size -= len(old)
            self._items[key] = value
            self._size += len(value)
            while self._size > self._limit:
                _, evicted = self._items.popitem(last=False)
                self._size -= len(evicted)


CACHE = ByteCache()


def render_photo(content: bytes, size: str) -> bytes:
    """A JPEG of the photo, upright and no larger than the size asks.

    Phones record orientation in EXIF rather than rotating pixels; applying
    it here means every browser shows the joint the right way up.
    """
    from PIL import Image, ImageOps

    image = Image.open(io.BytesIO(content))
    image = ImageOps.exif_transpose(image)
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    image.thumbnail((SIZES[size], SIZES[size]))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=82 if size == "thumb" else 88,
               optimize=True)
    return out.getvalue()


def unavailable_svg() -> bytes:
    """Shown in place of a photo Drive could not provide: a message, not a
    broken-image icon that looks like a page fault."""
    return (b'<svg xmlns="http://www.w3.org/2000/svg" width="480" height="320" '
            b'viewBox="0 0 480 320"><rect width="480" height="320" fill="#1d2430"/>'
            b'<text x="240" y="160" fill="#98a2b3" font-family="sans-serif" '
            b'font-size="16" text-anchor="middle">Photo unavailable from Drive '
            b'just now</text></svg>')


def photo_bytes(drive, photo, version, size: str) -> bytes:
    key = ("photo", photo.drive_file_id, version, size)
    cached = CACHE.get(key)
    if cached is None:
        cached = render_photo(drive.download(photo.drive_file_id), size)
        CACHE.put(key, cached)
    return cached


def sheet_bytes(drive, sheet):
    """The filed spreadsheet, and whether it is still what was filed.

    Only bytes matching the recorded hash are cached. A file edited by hand
    in Drive is fetched afresh every time and reported as such, so the page
    can say so rather than quietly showing a copy that no longer exists.
    """
    import hashlib

    key = ("sheet", sheet.id, sheet.content_hash)
    cached = CACHE.get(key)
    if cached is not None:
        return cached, True
    content = drive.download(sheet.drive_file_id)
    intact = hashlib.sha256(content).hexdigest() == sheet.content_hash
    if intact:
        CACHE.put(key, content)
    return content, intact


def sheet_grid(drive, sheet, render):
    """The sheet drawn as HTML, and whether it is still what was filed.

    Drawing a sheet takes most of a second; keyed by the sheet's recorded
    hash, it is drawn once. Only an intact sheet is kept — a file found
    edited is fetched and drawn afresh every time, so its warning shows.

    An edit made in Drive after a sheet was cached shows here only once the
    cache lets it go. That costs nothing that matters: the preview shows
    what the record says was filed, and the upload to Merit fetches the file
    from Drive and checks its hash itself, every time (ADR-0012).
    """
    key = ("grid", sheet.id, sheet.content_hash)
    cached = CACHE.get(key)
    if cached is not None:
        return cached.decode("utf-8"), True
    content, intact = sheet_bytes(drive, sheet)
    html = render(content)
    if intact:
        CACHE.put(key, html.encode("utf-8"))
    return html, intact
