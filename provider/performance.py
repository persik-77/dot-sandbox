"""Process-local, content-free measurements for the dedicated provider.

Timers are monotonic milliseconds. No guesses for stages outside the driver:
the HTTP owner can call queued()/acquired() and use stage('history'),
stage('attachments'), stage('tool') in the request_scope installed by manage.
"""
import asyncio
import hashlib
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
import time
from pathlib import Path
from typing import Optional


UNKNOWN = 'not_checked'
STAGES = ('history', 'attachments', 'queue', 'before_driver', 'worker_start', 'worker_prepare',
          'preflight', 'fill', 'upload', 'send_guard', 'send_fence', 'click_ack',
          'transfer', 'echo', 'first_frame', 'helper_seen', 'first_text',
          'submit_to_helper', 'submit_to_text', 'terminal', 'full', 'tool',
          'first_visible', 'first_write', 'ledger_complete', 'request_end')
ERRORS = ('browser_offline', 'login_required', 'binding_or_focus', 'draft',
          'upload_failed', 'cancelled_locally', 'verify_delivery', 'timeout',
          'invalid_response', 'transport_failure', 'server_offline', 'unauthorized',
          'invalid_health', 'health_unavailable')
_current: ContextVar[Optional['Timing']] = ContextVar('provider_timing', default=None)


def ms(start, end):
    return round((end - start) * 1000, 3)


def phases(start, queued, admitted, launch, submitted, first, final, finished):
    # One monotonic clock. Never infer helper start or network time from DOM output.
    points = (start, queued, admitted, launch, submitted, first, final, finished)
    if any(v is None for v in points) or any(b < a for a,b in zip(points,points[1:])):
        return None
    keys = ('ingress','queue','prepare','browser_send','wait_visible','remaining','commit')
    return {k: ms(a,b) for k,a,b in zip(keys,points,points[1:])}


class Stats:
    def __init__(self):
        self.browser: str | bool = UNKNOWN
        self.authorized: str | bool = UNKNOWN
        self.ready: str | bool = UNKNOWN
        self.error: str | None = None
        self.marker: Path | None = None
        self.target: str | None = None
        self.mismatch = False
        self.active: Optional['Timing'] = None
        self.busy = self.pending = self.warm = False
        self.requests = self.waiting = self.samples = 0
        self.total = 0.0
        self.streaming = UNKNOWN
        self.last = {}
        self.tags = deque(maxlen=256)


def stats(driver):
    if not hasattr(driver, '_performance'):
        driver._performance = Stats()
    return driver._performance


def direct_frame(name):
    return name.partition(':')[0].casefold() == 'direct'


class Timing:
    def __init__(self, state):
        self.state = state
        self.start = time.monotonic()
        self.entered: float | None = None
        self.values: dict = dict.fromkeys(STAGES)
        self.fragments = 0
        self.incremental = False
        self.benchmark = False
        self.dom = {}

    def observe(self, value, at, final):
        name, bar, text = value.partition('|')
        if not bar or name.strip() == 'ERROR' or not re.fullmatch(r'[A-Za-z0-9_./:-]{1,120}', name.strip()):
            return
        # Direct frames are parent output, not evidence of a child launch.
        if self.values['helper_seen'] is None and not direct_frame(name.strip()):
            self.values['helper_seen'] = ms(self.start, at)
        if text.strip():
            if self.values['first_text'] is None:
                self.values['first_text'] = ms(self.start, at)
            self.fragments += 1
            self.incremental |= not final


@contextmanager
def request_scope(driver):
    state = stats(driver)
    t = Timing(state)
    token = _current.set(t)
    state.requests += 1
    try:
        yield t
    finally:
        # A replay or a rejected HTTP request is not a new driver sample.
        if t.values['before_driver'] is not None:
            t.values['request_end'] = ms(t.start, time.monotonic())
        if t.entered is not None:
            state.waiting -= 1
        state.requests -= 1
        _current.reset(token)


def benchmark(driver):
    """Opt into renderer timing on this instrumented request only."""
    t = _current.get()
    if t and t.state is stats(driver):
        t.benchmark = True
        return t


def queued():
    t = _current.get()
    if t and t.entered is None:
        t.entered = time.monotonic()
        t.state.waiting += 1


def acquired():
    t = _current.get()
    if t and t.entered is not None:
        t.values['queue'] = ms(t.entered, time.monotonic())
        t.state.waiting -= 1
        t.entered = None


def mark(name):
    """HTTP owner: call at first validated visible content / successful write."""
    if name not in ('first_visible', 'first_write'):
        raise ValueError('unknown milestone')
    t = _current.get()
    if t and t.values[name] is None:
        t.values[name] = ms(t.start, time.monotonic())


@contextmanager
def stage(name, driver=None):
    if name not in STAGES:
        raise ValueError('unknown measurement')
    t = stats(driver).active if driver is not None else _current.get()
    start = time.monotonic()
    try:
        yield
    finally:
        if t:
            t.values[name] = (t.values[name] or 0) + ms(start, time.monotonic())


def begin(driver, tag):
    state = stats(driver)
    t = _current.get()
    if not t or t.state is not state:
        t = Timing(state)
    t.values['before_driver'] = ms(t.start, time.monotonic())
    state.active = t
    state.busy = True
    state.tags.append(tag)
    driver.submitted_at = driver.observed_at = None
    driver.terminal = False
    return t


def fingerprint(driver):
    # Desktop and AT-SPI already hold the SHA-256 of the paired URL.
    digest = getattr(driver, 'url_hash', None)
    if not digest:
        digest = hashlib.sha256(driver.url.encode()).hexdigest()
    return hashlib.sha256(digest.encode()).hexdigest()


def bind_state(driver, root):
    # The server owns the per-request ledger. This independent crash fence
    # prevents *any* new submit on an unreconciled desktop after restart.
    state = stats(driver)
    # chats in turns.db are only meaningful inside this dedicated parent.
    state.target = fingerprint(driver)
    pin = root / 'transport-target'
    state.mismatch = pin.is_symlink() or (pin.exists() and pin.read_text() != state.target)
    if state.mismatch:
        state.error = 'binding_or_focus'
    state.marker = root / 'verify-delivery'
    state.pending = os.path.lexists(state.marker)
    if state.pending:
        state.error = 'verify_delivery'


def sync_parent(path):
    if os.name == 'nt':
        return
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sending(driver):
    with stage('send_fence', driver):
        _sending(driver)


def _sending(driver):
    state = stats(driver)
    if state.pending:
        raise RuntimeError('verify delivery')
    if state.marker:
        pin = state.marker.with_name('transport-target')
        target = fingerprint(driver)
        if target != state.target or pin.is_symlink() or (pin.exists() and pin.read_text() != target):
            state.mismatch = True
            raise RuntimeError('wrong parent')
        if not pin.exists():
            with pin.open('x') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(target)
                f.flush()
                os.fsync(f.fileno())
        with state.marker.open('x') as f:
            f.write('Unconfirmed delivery. Inspect the dedicated Dot before resuming.\n')
            f.flush()
            os.fsync(f.fileno())
        sync_parent(state.marker)
    state.pending = True


def finish(driver, ok, error=None):
    state = stats(driver)
    t = state.active
    assert t is not None
    try:
        if ok and state.pending:
            if state.marker:
                state.marker.unlink()
                sync_parent(state.marker)
            state.pending = False
        state.streaming = UNKNOWN
        if ok and t.fragments:
            t.values['full'] = ms(t.start, time.monotonic())
            state.samples += 1
            state.total += t.values['full']
            state.streaming = ('incremental' if t.incremental and t.fragments > 1
                               else 'final_only' if not t.incremental else 'single_prefix')
        if driver.submitted_at is not None:
            submitted = ms(t.start, driver.submitted_at)
            t.values['transfer'] = round(submitted - t.values['before_driver'], 3)
            for source, delta in [('helper_seen', 'submit_to_helper'), ('first_text', 'submit_to_text')]:
                observed = t.values[source]
                if observed is not None and observed >= submitted:
                    t.values[delta] = round(observed - submitted, 3)
        state.last = t.values
        state.error = error if error in ERRORS else None
    finally:
        state.busy = False
        state.active = None


def health(driver) -> dict:
    """Synchronous snapshot. No DOM reads, model calls, identifiers or raw errors."""
    state = stats(driver)
    transport = type(driver).__name__
    if transport not in ('Browser', 'Desktop', 'Accessible'):
        transport = UNKNOWN
    browser, ready = state.browser, state.ready
    if transport == 'Browser':
        page = getattr(driver, 'page', None)
        if not page or page.is_closed():
            browser = ready = False
        elif page.url != driver.url:
            ready = False
    if state.mismatch or state.pending or state.busy or browser is False or state.authorized is False:
        ready = False
    profiles = [name for name in getattr(driver, 'provider_profiles', ())
                if isinstance(name, str) and re.fullmatch(r'(?:gpt-6\.2-(?:astra|sol)|(?:astra|sol)-6\.2-(?:low|medium|high|xhigh|max|ultra))', name)]
    waiting = max(0, state.requests - 1)
    return dict(server=True, browser=browser, authorized=state.authorized, ready=ready,
                transport=transport, warm=state.warm, busy=state.busy,
                pending_verification=state.pending and not state.busy,
                queue_length=state.waiting or waiting, requests_in_flight=state.requests,
                queue_source='turn_queue' if state.waiting else 'http_waiters',
                streaming=state.streaming, tools=UNKNOWN,
                vision=False if transport in ('Desktop', 'Accessible') else UNKNOWN,
                image_transport=transport == 'Browser' if transport != UNKNOWN else UNKNOWN,
                profiles=list(profiles), confirmed_profiles=UNKNOWN,
                samples=state.samples, average_latency_ms=round(state.total/state.samples, 3) if state.samples else None,
                last_ms={k: v for k, v in state.last.items() if k in STAGES and
                         (v is None or type(v) in (float, int))},
                last_error='binding_or_focus' if state.mismatch else state.error if state.error in ERRORS else None)


async def refresh(driver):
    state = stats(driver)
    if not state.busy and hasattr(driver, 'probe'):
        try:
            await asyncio.wait_for(driver.probe(), 1.5)
        except Exception:
            state.browser = state.authorized = UNKNOWN
            state.ready = False
            state.error = 'browser_offline'
    return health(driver)
