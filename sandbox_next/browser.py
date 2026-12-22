"""Private 0.7.5 candidate: explicit single-pass Browser/Desktop comparison.

No discovery, network, process launch, navigation, driver construction or default
route. The embedding owner supplies already-bound drivers and trusted in-process
observers. Model output, project files and HTTP input cannot supply adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Callable, Literal, Protocol


class Refused(Exception):
    """Fixed reason code; no prompt, path, endpoint or driver error is logged."""


def need(ok: bool, code: str) -> None:
    if not ok:
        raise Refused(code)


def canonical_digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return sha256(raw).hexdigest()


def ident(x: object) -> bool:
    return type(x) is str and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,127}", x) is not None


def hex64(x: object) -> bool:
    return type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x) is not None


def relpath(x: object) -> bool:
    return type(x) is str and len(x) <= 1024 and all(ident(part) for part in x.split("/"))


Mode = Literal["browser", "desktop"]
Phase = Literal["start", "input", "first", "terminal"]


@dataclass(frozen=True, slots=True)
class Scope:
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    path: str  # exact path of the approved fixture in the isolated copy


@dataclass(frozen=True, slots=True)
class Pin:
    profile: str
    page: str       # trusted stable tab identity, not its title
    document: str   # non-recycled document/loader generation, not URL alone
    url_sha256: str # raw UTF-8 URL bytes, as in provider061.Desktop.url_hash


@dataclass(frozen=True, slots=True, repr=False)
class Case:
    workload: str
    baseline_sha256: str  # identical verified pre-turn state, settings and observer units
    prompt: str
    answer: str     # independent oracle for this bounded fixture only


@dataclass(frozen=True, slots=True)
class Event:
    kind: Phase
    turn: str
    pin: Pin
    ns: int         # host monotonic nanoseconds, not time read from DOM or model text
    value: str = "" # exact accepted input / visible answer-bearing prefix / final text
    baseline_sha256: str = ""  # independently observed starting conditions; start only


@dataclass(frozen=True, slots=True)
class Measurement:
    mode: Mode
    turn: str
    pair: str
    input_ns: int
    first_after_input_ns: int
    terminal_after_input_ns: int
    total_ns: int


@dataclass(frozen=True, slots=True)
class Delta:
    """Signed Browser minus Desktop differences for ONE matched pair, ns."""
    input_ns: int
    first_after_input_ns: int
    terminal_after_input_ns: int
    total_ns: int


class Authority(Protocol):
    def utc_seconds(self) -> int: ...
    def active(self, owner: str, task: str, approval_sha256: str) -> dict | None:
        """Trusted current grant for this exact digest; revocations survive restart."""
        ...
    def claim_once(self, owner: str, task: str, turn: str, approval_sha256: str) -> bool:
        """Atomically revalidate approval and claim (owner,task,turn), across modes/restarts."""
        ...


class Source(Protocol):
    def pin(self) -> Pin:
        """Authenticated exact live selection; fail if unknown or more than one."""
        ...
    async def once(self, case: Case, turn: str, boundary: Callable[[], None],
                   observed: Callable[[Event], None]) -> None:
        """Check approved baseline; emit events from the same exclusive transaction.
        Call boundary INSIDE the target-conditional submit, before the single effect.
        Abort if it raises; no alternate target, reconnection, replay or resubmit.
        """
        ...


class Lease(Protocol):
    def endpoint(self) -> str: ...


class Peer(Protocol):
    def is_connected(self) -> bool: ...
    @property
    def contexts(self) -> list: ...


class Page(Protocol):
    url: str
    def is_closed(self) -> bool: ...


class BrowserDriver(Protocol):
    """Structural subset of the existing provider061.transport.Browser, post-attach."""
    attach_path: object
    lease: Lease
    peer: Peer
    context: object
    page: Page
    bound_page: Page
    url: str
    def matches(self) -> bool: ...


class BrowserTurn(Protocol):
    async def __call__(self, driver: BrowserDriver, case: Case, turn: str,
                       boundary: Callable[[], None], observed: Callable[[Event], None]) -> None: ...


class AttachedBrowser:
    """Reuse an explicit provider061 Browser attach; never start/repair it here."""
    def __init__(self, driver: BrowserDriver, *, exact_driver_type: type,
                 expected_path: object, pin: Pin, witness: Callable[[BrowserDriver], Pin],
                 single_turn: BrowserTurn):
        need(type(driver) is exact_driver_type and expected_path is not None and
             driver.attach_path == expected_path and driver.lease is not None and
             driver.peer is not None and driver.bound_page is not None, "attach-required")
        self._d, self._path, self._want = driver, expected_path, pin
        self._witness, self._single = witness, single_turn
        self._lease, self._peer = driver.lease, driver.peer
        self._page, self._context = driver.bound_page, driver.context
        try:
            self._endpoint = self._lease.endpoint()
            need(type(self._endpoint) is str and bool(self._endpoint), "unverified-lease")
            self.pin()
        except Exception:
            raise Refused("unverified-attach") from None

    def pin(self) -> Pin:
        d = self._d
        try:
            need(d.attach_path == self._path and d.lease is self._lease and d.peer is self._peer
                 and self._lease.endpoint() == self._endpoint and self._peer.is_connected() is True
                 and d.context is self._context and len(self._peer.contexts) == 1
                 and self._peer.contexts[0] is self._context and d.page is self._page
                 and d.bound_page is self._page and self._page.is_closed() is False
                 and d.matches() is True and d.url == self._page.url
                 and sha256(d.url.encode("utf-8")).hexdigest() == self._want.url_sha256,
                 "target-changed")
            now = self._witness(d)
            need(type(now) is Pin and now == self._want, "target-changed")
            return now
        except Exception:
            raise Refused("target-changed") from None

    async def once(self, case: Case, turn: str, boundary: Callable[[], None],
                   observed: Callable[[Event], None]) -> None:
        self.pin()
        await self._single(self._d, case, turn, boundary, observed)
        self.pin()


def plan(scope: Scope, pin: Pin, case: Case, mode: Mode, turn: str) -> tuple[str, str]:
    """Trusted owner can pin the returned per-turn digest before measuring."""
    need(type(scope) is Scope and type(pin) is Pin and type(case) is Case, "missing-plan")
    need(type(mode) is str and mode in ("browser", "desktop") and ident(turn), "explicit-mode")
    need(all(ident(x) for x in (scope.owner, scope.actor, scope.project, scope.task,
                               scope.revision, pin.profile, pin.page, pin.document, case.workload))
         and relpath(scope.path), "invalid-binding")
    need(hex64(pin.url_sha256) and hex64(case.baseline_sha256), "invalid-pin")
    for value in (case.prompt, case.answer):
        need(type(value) is str and 0 < len(value) <= 131072 and bool(value.strip()), "invalid-oracle")
    try:
        pair = canonical_digest(["pair/0.7.5", scope.owner, scope.actor, scope.project,
                                 scope.task, scope.revision, scope.path, pin.profile, pin.page,
                                 pin.document, pin.url_sha256, case.workload, case.baseline_sha256,
                                 case.prompt, case.answer])
        return pair, canonical_digest(["turn/0.7.5", pair, mode, turn])
    except (ValueError, UnicodeError):
        raise Refused("invalid-oracle") from None


def grant_pin(a: Authority, scope: Scope, approval: str, mode: Mode) -> str:
    g = a.active(scope.owner, scope.task, approval)
    need(type(g) is dict and set(g) == {"owner", "actor", "project", "task", "revision",
                                       "expires", "operations", "paths"}, "inactive-grant")
    need(all(type(g[k]) is str and g[k] == getattr(scope, k)
             for k in ("owner", "actor", "project", "task", "revision")), "wrong-scope")
    now = a.utc_seconds()
    need(type(now) is int and type(g["expires"]) is int and 0 <= now < g["expires"], "expired")
    for key, check, wanted in (("operations", ident, "measure." + mode),
                               ("paths", relpath, scope.path)):
        values = g[key]
        need(type(values) is list and all(check(x) for x in values) and
             len(values) == len(set(values)) and wanted in values, "not-granted")
    return canonical_digest(g)


class Selector:
    """Instance confined to one owner event loop. No default, no results from wire."""
    def __init__(self, *, authority: Authority, browser: AttachedBrowser | None = None,
                 desktop: Source | None = None):
        self._authority, self._browser, self._desktop = authority, browser, desktop
        self._ok: dict[str, Measurement] = {}
        self._busy = False

    async def measure(self, *, mode: Mode, scope: Scope, pin: Pin, case: Case,
                      turn: str) -> Measurement:
        pair, approval = plan(scope, pin, case, mode, turn)
        source = self._browser if mode == "browser" else self._desktop
        need(source is not None and (mode != "browser" or type(source) is AttachedBrowser),
             "selected-source-unavailable")
        need(not self._busy and turn not in self._ok, "turn-unavailable")
        self._busy = True
        live, failed, crossed = True, False, False
        times: list[int] = []
        phases = ("start", "input", "first", "terminal")
        try:
            initial = grant_pin(self._authority, scope, approval, mode)
            def guard() -> None:
                nonlocal failed
                try:
                    need(live and not failed and grant_pin(self._authority, scope, approval, mode)
                         == initial, "grant-changed")
                    actual = source.pin()
                    need(type(actual) is Pin and actual == pin, "target-changed")
                except BaseException:
                    failed = True
                    raise

            def boundary() -> None:
                nonlocal crossed, failed
                guard()
                if crossed or len(times) != 1:
                    failed = True
                    raise Refused("invalid-boundary")
                crossed = True

            def observe(e: Event) -> None:
                nonlocal failed
                guard()
                try:
                    n = len(times)
                    need(type(e) is Event and n < 4 and type(e.kind) is str and e.kind == phases[n]
                         and type(e.turn) is str and e.turn == turn and type(e.pin) is Pin
                         and e.pin == pin and type(e.ns) is int and 0 <= e.ns < 2**63
                         and (not times or e.ns >= times[-1]) and type(e.value) is str
                         and type(e.baseline_sha256) is str and e.baseline_sha256 ==
                         (case.baseline_sha256 if n == 0 else ""),
                         "invalid-observation")
                    need(crossed == (n > 0), "unfenced-observation")
                    if n == 0:
                        need(e.value == "", "invalid-start")
                    elif n == 1:
                        need(e.value == case.prompt, "input-not-verified")
                    elif n == 2:
                        need(bool(e.value.strip()) and case.answer.startswith(e.value), "no-answer-prefix")
                    else:
                        need(e.value == case.answer, "response-not-verified")
                    times.append(e.ns)
                except BaseException:
                    failed = True
                    raise

            guard()
            need(self._authority.claim_once(scope.owner, scope.task, turn, approval) is True, "already-attempted")
            guard()
            await source.once(case, turn, boundary, observe)
            guard()
            need(crossed and len(times) == 4, "incomplete")
            start, sent, first, final = times
            row = Measurement(mode, turn, pair, sent-start, first-sent, final-sent, final-start)
            self._ok[turn] = row
            return row
        except Exception:
            # Never forward even a Refused raised by an external adapter: its text
            # could contain a transcript or endpoint. No effect is retried.
            raise Refused("measurement-unverified") from None
        finally:
            live, self._busy = False, False

    def compare(self, *, browser_turn: str, desktop_turn: str) -> Delta:
        need(ident(browser_turn) and ident(desktop_turn), "unverified-pair")
        b, d = self._ok.get(browser_turn), self._ok.get(desktop_turn)
        need(b is not None and d is not None and b.mode == "browser" and d.mode == "desktop"
             and b.pair == d.pair, "unverified-pair")
        return Delta(b.input_ns-d.input_ns, b.first_after_input_ns-d.first_after_input_ns,
                     b.terminal_after_input_ns-d.terminal_after_input_ns, b.total_ns-d.total_ns)
