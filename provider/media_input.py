"""One explicitly approved turn. No capability is inferred from an upload.

approve and observe are trusted synchronous server hooks, never request fields.
observe must read authenticated runtime events, NOT model/dispatcher text, UI
state or echoed request data. Missing events disable this path. Buffer the whole
answer (including tools) until Batch.finish(actual_helper_id) succeeds.
"""
import hashlib
import re
import secrets
from dataclasses import dataclass

import media_input_mp4 as mp4
import vision as vision
from provider_api import EFFORTS
from vision_https import VisionError

# Requested transport -> required *child* input, including a separate proof
# of decoded audio. A file with an audio track is still just a file.
_INPUT = {'image_sequence': ('images', False), 'extracted_frames': ('images', False),
          'file_only': ('file', False), 'native_video': ('video', False),
          'native_av': ('video', True)}
_MAX_TOTAL = 16 * 1024**2
_ID = re.compile(r'[A-Za-z0-9_./:-]{1,120}')
_PREPARED = object()


class Unconfirmed(VisionError):
    """Capability/actual input absent or inconsistent. Never retry by changing mode."""


def _require(ok):
    if not ok:
        raise VisionError('invalid media_input request')


def _identifier(value):
    return type(value) is str and value != 'ERROR' and _ID.fullmatch(value) is not None


def validate_part(part, role):
    """Syntax hook for core_inputs.normalize. Never fetch external media."""
    _require(role == 'user' and type(part) is dict and set(part) == {'type', 'mode', 'data', 'sound'}
             and part['type'] == 'media073' and type(part['mode']) is str and part['mode'] in _INPUT
             and type(part['sound']) is bool)
    mode, sound, data = part['mode'], part['sound'], part['data']
    if mode == 'image_sequence':
        _require(not sound and type(data) is list and 1 <= len(data) <= vision.MAX_IMAGES and
                 all(type(url) is str and url.startswith('data:image/') and
                     len(url) <= 40 + 4 * ((vision.MAX_BYTES + 2) // 3) for url in data))
    else:
        _require(type(data) is str and data.startswith('data:video/mp4;base64,') and
                 len(data) <= 40 + 4 * ((mp4.MAX_BYTES + 2) // 3))
        if mode in ('native_video', 'native_av'):
            _require(sound == (mode == 'native_av'))


@dataclass(frozen=True)
class Request:
    turn: str
    model: str
    effort: str
    resume: str | None
    mode: str
    sound: bool  # source audio, even when only extracting frames locally
    source_sha256: tuple[str, ...]


def _approve(request, approve):
    grants = ['images'] if request.mode == 'image_sequence' else ['video']
    if request.sound:
        grants.append('sound')
    try:
        if all(approve(request, grant) is True for grant in grants):
            return
    except Exception:
        pass
    raise VisionError('media approval missing or revoked')


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _observe(request, observe, nonce, *, child=None, digests=None, count=1):
    phase = 'capability' if digests is None else 'received'
    kind, audio = _INPUT[request.mode]
    expected = dict(phase=phase, turn=request.turn, nonce=nonce, model=request.model,
                    effort=request.effort, resumed=request.resume is not None,
                    child=request.resume if phase == 'capability' else child, input=kind, audio=audio)
    if digests is not None:
        expected['sha256'] = list(digests)
    try:
        event = observe(phase, request.turn, nonce)
        if phase == 'capability':
            capacity = event.get('max_items')
            if type(capacity) is not int or capacity < count:
                raise Unconfirmed('insufficient media capacity')
            expected['max_items'] = capacity
        if (type(event) is dict and event.keys() == expected.keys() and
                all(type(event[k]) is type(v) and event[k] == v for k, v in expected.items())):
            return
    except Exception:
        pass
    raise Unconfirmed('media capability unconfirmed' if phase == 'capability'
                      else 'actual child media input unconfirmed')


def prepare(part, *, turn, model, effort, approve, observe=None, resume=None):
    """Prepare one job-bound batch. Supply canonical model/effort, not a profile."""
    validate_part(part, 'user')
    _require(_identifier(turn) and (resume is None or _identifier(resume)) and
             type(model) is str and model in EFFORTS and effort in EFFORTS[model])
    mode, sound = part['mode'], part['sound']
    urls = tuple(part['data']) if mode == 'image_sequence' else ()
    raw = b''
    if urls:
        hashes = []
        total = 0
        for url in urls:
            _require(type(url) is str and url.startswith('data:image/'))
            _, data = vision._read(url)  # validated inline-only above
            total += len(data)
            _require(total <= _MAX_TOTAL)
            hashes.append(_sha(data))
    else:
        raw = mp4.decode(part['data'])
        hashes = [_sha(raw)]
    request = Request(turn, model, effort, resume, mode, sound, tuple(hashes))
    nonce = secrets.token_hex(16)
    _approve(request, approve)
    _observe(request, observe, nonce, count=len(hashes))
    times = ()
    if not urls:
        raw, times = mp4.prepare(raw, sound, extract=mode == 'extracted_frames')
        if times:
            urls = tuple(raw)
            _observe(request, observe, nonce, count=len(urls))
    if urls:
        payloads = vision.prepare_images(urls)
        _require(sum(len(p['buffer']) for p in payloads) <= _MAX_TOTAL)
    else:
        payloads = [dict(name='media-' + secrets.token_hex(12) + '.mp4', mimeType='video/mp4', buffer=raw)]
    _approve(request, approve)
    return Batch(request, nonce, approve, observe, payloads, times, _PREPARED)


class Batch:
    """Opaque Browser.turn(images=...) argument. Keep intact; no copying into a list."""

    def __init__(self, request, nonce, approve, observe, payloads, times, provenance):
        _require(provenance is _PREPARED)
        self._request, self._nonce = request, nonce
        self._approve, self._observe = approve, observe
        self._files = tuple((p['name'], p['mimeType'], p['buffer']) for p in payloads)
        self._digests = tuple(_sha(data) for _, _, data in self._files)
        self._scope = vision._active.get()
        self._times = times
        self._state = 'prepared'

    def __len__(self):
        return len(self._files)

    def __iter__(self):
        # Browser._submit checks these names in the same JS task as the click.
        for name, _, _ in self._files:
            yield {'name': name}

    def description(self):
        req = self._request
        return dict(method='media073', requested_mode=req.mode, coverage='prepared',
                    count=len(self), frame_ms=list(self._times),
                    contains_audio=req.sound and not self._times)

    def _check(self, *, capability=True):
        if self._state == 'closed':
            raise Unconfirmed('media turn already closed')
        try:
            if self._scope is not vision._active.get():
                raise VisionError('media scope mismatch')
            if self._scope is not None:
                self._scope.check()
            _approve(self._request, self._approve)
            if capability:
                _observe(self._request, self._observe, self._nonce, count=len(self))
        except BaseException:
            self._state = 'closed'
            raise

    async def _attach(self, page):
        from vision_ui import upload
        if self._state != 'prepared':
            raise Unconfirmed('media batch cannot be resubmitted')
        self._state = 'uploading'
        try:
            self._check()
            files = [dict(name=name, mimeType=mime, buffer=data) for name, mime, data in self._files]
            await upload(page, files, self._check)
            self._check()
            self._state = 'attached'
        except BaseException:
            self._state = 'closed'
            raise

    def finish(self, helper):
        """Once, after the terminal reply. No receipt -> no answer, cache or tool call."""
        req = self._request
        try:
            if (self._state != 'attached' or not _identifier(helper) or
                    (req.resume is not None and helper != req.resume)):
                raise Unconfirmed('actual child media input unconfirmed')
            self._check(capability=False)
            _observe(req, self._observe, self._nonce, child=helper, digests=self._digests)
            self._check(capability=False)
            kind, audio = _INPUT[req.mode]
            return dict(self.description(), coverage='child_attested', mode=req.mode,
                        child_input=kind, native_video=kind == 'video', native_audio=audio,
                        confirmed_model=req.model, confirmed_effort=req.effort)
        finally:
            self._state = 'closed'


def render(messages, skip=0, **hooks):
    """Alternative to inputs.render only for a single active media_input part.

    All other active content must be text. Never include bytes in the prompt.
    Caller must force a fresh turn or an exact continuation, as for inputs.render.
    """
    _require(0 <= skip < len(messages) and (not skip or hooks.get('resume') is not None) and
             messages[-1]['role'] == 'user' and
             all(not isinstance(m['content'], list) for m in messages[skip:-1]))
    parts: list[dict] = messages[-1]['content']
    _require(isinstance(parts, list) and all(type(p) is dict and p.get('type') in ('text', 'media073') for p in parts))
    media = [p for p in parts if p['type'] == 'media073']
    _require(len(media) == 1 and all(type(p.get('text')) is str for p in parts if p['type'] == 'text'))
    batch = prepare(media[0], **hooks)
    record = batch.description()
    safe = [record if p is media[0] else dict(type='text', text=p['text']) for p in parts]
    rendered = dict(messages[-1], content=safe)
    # Preserve continuation indices, but don't expose skipped attachments even
    # if this return value is inspected outside server.prompt's resume slice.
    prefix = [dict(m, content='') if isinstance(m['content'], list) else m for m in messages[:skip]]
    return [*prefix, *messages[skip:-1], rendered], batch, [record]
