"""Vision input → in-memory Playwright FilePayload. No disk, logs or OCR.

prepare_image runs in asyncio.to_thread. Per image: 8 MiB before and after,
8192 px/axis, 16 MP; static PNG/JPEG/WebP only. Downsample to 3072 px
(long edge) without upscaling. Output contains pixels, not source metadata.
"""

import base64
import binascii
import hashlib
import io
import secrets
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock

from vision070_https import VisionError, fetch

MAX_BYTES = 8 * 1024**2
MAX_SIDE = 8192
MAX_PIXELS = 16_000_000
TARGET_SIDE = 3072
MAX_IMAGES = 6
MAX_TOTAL_BYTES = 20 * 1024**2
MAX_CACHE_ENTRIES = 12
VERSION = 'vision070-v1'
_active: ContextVar = ContextVar('vision070_cache', default=None)
_FORMATS = {'image/png': ('PNG', 'png'), 'image/jpeg': ('JPEG', 'jpg'),
            'image/webp': ('WEBP', 'webp')}


def _read(url):
    if not isinstance(url, str):
        raise VisionError('image_url.url must be a string')
    if url[:5].lower() != 'data:':
        return fetch(url, MAX_BYTES)
    comma = url.find(',', 5, 40)
    header = url[5:comma].lower() if comma >= 0 else ''
    mime, _, encoding = header.partition(';')
    if mime not in _FORMATS or encoding != 'base64':
        raise VisionError('expected base64 PNG, JPEG or WebP data URI')
    if len(url) - comma - 1 > 4 * ((MAX_BYTES + 2) // 3):
        raise VisionError('image byte limit exceeded')
    try:
        data = base64.b64decode(url[comma + 1:], validate=True)
    except (ValueError, binascii.Error):
        raise VisionError('invalid image base64') from None
    if not data or len(data) > MAX_BYTES:
        raise VisionError('empty image or byte limit exceeded')
    return mime, data


def _dimensions(width, height):
    if min(width, height) < 1 or max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise VisionError('image resolution limit exceeded')


def _png_pixels(data):
    # Check chunk boundaries before Pillow and omit ancillary compressed text
    # and profiles. A decoder alone may stop at the first IEND in a stack.
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise VisionError('invalid PNG')
    pos = 8
    result = bytearray(data[:8])
    view = memoryview(data)
    for index in range(4096):
        length = int.from_bytes(data[pos:pos + 4], 'big')
        tag = data[pos + 4:pos + 8]
        end = pos + 8 + length
        if (end + 4 > len(data) or binascii.crc32(view[pos + 4:end]) !=
                int.from_bytes(data[end:end + 4], 'big')):
            raise VisionError('invalid PNG chunk')
        if index == 0:
            if tag != b'IHDR' or length != 13:
                raise VisionError('invalid PNG header')
            _dimensions(int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big'))
        elif tag in (b'IHDR', b'acTL', b'fcTL', b'fdAT'):
            raise VisionError('animated or invalid PNG')
        if tag in (b'IHDR', b'PLTE', b'IDAT', b'IEND', b'tRNS', b'eXIf'):
            result.extend(view[pos:end + 4])
        elif tag[0] & 32 == 0:
            raise VisionError('unsupported PNG chunk')
        pos = end + 4
        if tag == b'IEND':
            if length or pos != len(data):
                raise VisionError('invalid PNG end')
            return bytes(result)
    raise VisionError('PNG chunk limit exceeded')


def _check_webp(data):
    # Some Pillow/libwebp versions allocate on open, before Image.size is available.
    if (data[:4] != b'RIFF' or data[8:12] != b'WEBP' or
            int.from_bytes(data[4:8], 'little') != len(data) - 8):
        raise VisionError('invalid WebP')
    pos = 12
    canvas = frame = None
    for _ in range(64):
        if pos >= len(data):
            break
        tag = data[pos:pos + 4]
        n = int.from_bytes(data[pos + 4:pos + 8], 'little')
        head = data[pos + 8:pos + 8 + min(10, n)]
        pos += 8 + n + n % 2
        if tag in (b'ANIM', b'ANMF'):
            raise VisionError('animated images not supported')
        if tag == b'VP8X' and len(head) == 10 and canvas is None:
            canvas = (1 + int.from_bytes(head[4:7], 'little'), 1 + int.from_bytes(head[7:10], 'little'))
            _dimensions(*canvas)
        elif tag == b'VP8 ' and len(head) == 10 and frame is None:
            frame = (int.from_bytes(head[6:8], 'little') & 16383, int.from_bytes(head[8:10], 'little') & 16383)
        elif tag == b'VP8L' and len(head) >= 5 and frame is None:
            bits = int.from_bytes(head[1:5], 'little')
            frame = (1 + (bits & 16383), 1 + ((bits >> 14) & 16383))
        elif tag not in (b'ALPH', b'ICCP', b'EXIF', b'XMP '):
            raise VisionError('invalid WebP chunk')
    if pos != len(data) or frame is None or (canvas is not None and frame != canvas):
        raise VisionError('invalid WebP dimensions')
    _dimensions(*frame)


def _render(data, mime):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise VisionError('Vision requires Pillow with PNG, JPEG and WebP support') from None
    fmt, _ = _FORMATS[mime]
    if fmt == 'WEBP':
        _check_webp(data)
    if fmt == 'PNG':
        data = _png_pixels(data)
    try:
        stream = io.BytesIO(data)
        with Image.open(stream, formats=[fmt]) as im:
            if im.format != fmt or getattr(im, 'n_frames', 1) != 1:
                raise VisionError('mismatched or animated image')
            _dimensions(*im.size)
            # Start after the JPEG header (an EXIF thumbnail can have its own EOI).
            if fmt == 'JPEG' and data.find(b'\xff\xd9', stream.tell()) != len(data) - 2:
                raise VisionError('invalid JPEG end')
            im.load()
            alpha = 'A' in im.getbands() or 'transparency' in im.info
            pixels = ImageOps.exif_transpose(im) if im.getexif().get(274, 1) != 1 else im
            mode = 'RGBA' if alpha else 'RGB'
            if pixels.mode != mode:
                pixels = pixels.convert(mode)
            pixels.info.clear()
            pixels.thumbnail((TARGET_SIDE, TARGET_SIDE), getattr(Image, 'Resampling', Image).LANCZOS)
            out = io.BytesIO()
            options = {'JPEG': {'quality': 95, 'subsampling': 0}, 'WEBP': {'lossless': True, 'method': 2}}
            pixels.save(out, fmt, **options.get(fmt, {}))
            if out.tell() > MAX_BYTES:
                raise VisionError('processed image byte limit exceeded')
            return out.getvalue()
    except VisionError:
        raise
    except Exception:
        raise VisionError('invalid image, unsupported codec or MIME mismatch') from None


class VisionCache:
    """One bounded in-memory LRU per trusted owner/dialog, never keyed by URL.

    Use `with cache.active():` around preparation AND attach. asyncio.to_thread
    carries the scope. Without a trusted binding no caching takes place. The
    access callback must be synchronous, local, thread-safe and return True.
    Revoke on context loss, permission loss, cancellation or session teardown.
    """

    def __init__(self, owner: str, dialog: str, allowed):
        if not all(isinstance(s, str) and s.strip() for s in (owner, dialog)) or not callable(allowed):
            raise VisionError('missing Vision access scope')
        self._scope = (owner, dialog)
        self._allowed = allowed
        self._lock = RLock()
        self._entries = OrderedDict()
        self.cached_bytes = 0
        self._revoked = False

    def revoke(self):
        with self._lock:
            self._revoked = True
            self._entries.clear()
            self.cached_bytes = 0

    def check(self):
        with self._lock:
            try:
                allowed = not self._revoked and self._allowed(*self._scope) is True
            except Exception:
                allowed = False
            if not allowed or self._revoked:
                self.revoke()
                raise VisionError('Vision access revoked or unconfirmed')

    @contextmanager
    def active(self):
        self.check()
        token = _active.set(self)
        try:
            yield self
        finally:
            _active.reset(token)

    def _process(self, data, mime):
        key = (self._scope, VERSION, mime, TARGET_SIDE, MAX_SIDE, MAX_PIXELS, MAX_BYTES,
               hashlib.sha256(data).digest())
        with self._lock:
            self.check()
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key]
        buffer = _render(data, mime)
        with self._lock:
            self.check()
            if key not in self._entries:
                self._entries[key] = buffer
                self.cached_bytes += len(buffer)
                while len(self._entries) > MAX_CACHE_ENTRIES or self.cached_bytes > MAX_TOTAL_BYTES:
                    self.cached_bytes -= len(self._entries.popitem(last=False)[1])
        return buffer


class _Prepared(dict):
    """FilePayload with local provenance; metadata isn't passed to Playwright."""

    def __init__(self, mime, buffer, source_size):
        name = 'vision-' + secrets.token_hex(12) + '.' + _FORMATS[mime][1]
        super().__init__(name=name, mimeType=mime, buffer=buffer)
        self.original = name, mime, buffer
        self.source_size = source_size
        self.scope = _active.get()

    def __repr__(self):
        return '<Vision image>'


def prepare_image(url: str) -> dict:
    cache = _active.get()
    if cache is not None:
        cache.check()
    mime, data = _read(url)
    buffer = cache._process(data, mime) if cache is not None else _render(data, mime)
    return _Prepared(mime, buffer, len(data))


def _count(images):
    if not isinstance(images, (list, tuple)) or not 1 <= len(images) <= MAX_IMAGES:
        raise VisionError('expected 1 to 6 images')


def validate_images(images):
    """Accept only prepared images or a live, approved media073 transport batch."""
    if not isinstance(images, (list, tuple)):
        from media073 import Batch
        if type(images) is Batch:
            images._check()
            return
    _count(images)
    scope = _active.get()
    if scope is not None:
        scope.check()
    names = set()
    source = output = 0
    for payload in images:
        if not isinstance(payload, _Prepared):
            raise VisionError('unverified image payload')
        if payload.scope is not scope:
            raise VisionError('image access scope mismatch')
        name, mime, data = payload.original
        if (name in names or len(data) > MAX_BYTES or payload.source_size > MAX_BYTES or
                payload != dict(name=name, mimeType=mime, buffer=data)):
            raise VisionError('duplicate or modified image payload')
        names.add(name)
        source += payload.source_size
        output += len(data)
        if max(source, output) > MAX_TOTAL_BYTES:
            raise VisionError('total image byte limit exceeded')


def prepare_images(urls):
    """Prepare in order and stop at first error; never return a partial batch."""
    _count(urls)
    batch = []
    for url in urls:
        batch.append(prepare_image(url))
        validate_images(batch)
    return batch


async def attach(page, images) -> None:
    """Attach to one dedicated Browser composer, raising on any uncertainty."""
    from vision070_ui import upload
    validate_images(images)
    if not isinstance(images, (list, tuple)):
        await images._attach(page)
        return
    batch = tuple(images)
    await upload(page, [dict(p) for p in batch], lambda: validate_images(batch))
    validate_images(batch)
