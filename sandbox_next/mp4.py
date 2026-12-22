"""Opt-in macOS fixed-operation preview. Never launches a local process."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import time
from dataclasses import dataclass
from typing import Protocol

MAX_INPUT = 128 * 1024
TREE_BYTES = 256 * 1024 * 1024
WIDTH, HEIGHT, FRAMES = 160, 90, 4
FRAME_BYTES = WIDTH * HEIGHT * 3
PROBE_LIMIT = 8192
TIME_NS = 8_000_000_000
GRANT_KEYS = frozenset(("owner", "actor", "project", "task", "revision", "expires", "operations", "paths"))


class Refused(Exception):
    """Fixed category only. Never expose a decoder diagnostic."""


class InvalidMedia(Refused):
    pass


class Limit(Refused):
    pass


class CleanupUnknown(Refused):
    """Owner must quarantine this job. Never retry a submission."""


def need(test, code="invalid"):
    if not test:
        raise Refused(code)


def uint(value, lo=0, hi=2**63 - 1):
    return type(value) is int and lo <= value <= hi


def digest(b):
    return hashlib.sha256(b).hexdigest()


def pin(s):
    return type(s) is str and re.fullmatch(r"[a-f0-9]{64}", s) is not None


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def alias(x):
    return (type(x) is str and len(x) <= 256 and x.endswith(".mp4") and
            all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", p) for p in x.split("/")))


@dataclass(frozen=True)
class Job:
    run: str
    binding: str
    input_sha: str
    deadline_ns: int


@dataclass(frozen=True)
class Guard:
    job: Job
    challenge: str
    ceiling: int
    accounting: str
    enforced: bool
    sealed_membership: bool
    independent_watchdog: bool
    isolated_copy: bool
    no_egress: bool
    sanitized_runtime: bool
    tools_pinned: bool


@dataclass(frozen=True)
class End:
    job: Job
    challenge: str
    all_processes_gone: bool
    temporary_data_removed: bool


@dataclass(frozen=True)
class Output:
    job: Job
    phase: str
    status: str
    stdout: bytes


class Authority(Protocol):
    def allows(self, binding: str, utc: int, /) -> bool:
        """Authenticate exact current owner grant, source and operation; deny revoked."""


class Boundary(Protocol):
    def prepare(self, job: Job, /) -> None:
        """Reserve empty stopped disposable unit under this unique ID; no media."""
    def observe(self, job: Job, challenge: str, /) -> Guard:
        """Trusted independent OS/supervisor observation, never from decoder."""
    def invoke(self, job: Job, phase: str, argv: tuple[str, ...], source: bytes,
               max_stdout: int, /) -> Output:
        """One isolated, deadline-bound execution of the pinned binary; see REPORT."""
    def close(self, job: Job, /) -> None:
        """Idempotently stop whole unit, reap it, remove its private resources."""
    def ended(self, job: Job, challenge: str, /) -> End:
        """Independent fresh teardown evidence, including no reservation on prepare fault."""


@dataclass(frozen=True)
class Preview:
    source_sha256: str
    audio_tracks: int
    frames_rgb24: tuple[bytes, ...]
    width: int = WIDTH
    height: int = HEIGHT


def _binding(g, q, src):
    need(type(g) is dict and g.keys() == GRANT_KEYS, "grant")
    need(type(q) is dict and set(q) == {"owner","actor","project","task","revision",
                                          "operation","path","sha256"}, "request")
    for k in ("owner", "actor", "project", "task", "revision"):
        need(type(g[k]) is str and re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", g[k])
             and type(q[k]) is str and q[k] == g[k], "identity")
    need(uint(g["expires"]) and type(g["operations"]) is list and
         g["operations"] == ["read"] and type(g["paths"]) is list and
         alias(q["path"]) and g["paths"] == [q["path"]] and q["operation"] == "read", "scope")
    need(pin(q["sha256"]) and q["sha256"] == digest(src), "source")
    return digest(canonical({"grant":g, "request":q, "purpose":"mp4.preview075"}))


def _ftyp(src):
    if (len(src) < 16 or src[4:8] != b"ftyp" or
        not 16 <= int.from_bytes(src[:4],"big") <= len(src) or
        src[8:12] not in (b"isom", b"iso5", b"mp41", b"mp42", b"avc1")):
        raise InvalidMedia("container")


def _layout(raw):
    def unique(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise ValueError()
            d[k] = v
        return d
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        tracks = doc["streams"]
        if type(tracks) is not list or not 1 <= len(tracks) <= 8:
            raise ValueError()
        video, audio, indices = [], 0, set()
        for row in tracks:
            i = row["index"]
            if not uint(i, 0, 255) or i in indices:
                raise ValueError()
            indices.add(i)
            kind = row["codec_type"]
            if kind == "video":
                if row["codec_name"] != "h264" or not all(uint(row[k], 1, 2**31-1)
                                                           for k in ("width","height")):
                    raise ValueError()
                if max(row["width"], row["height"]) > 4096 or row["width"]*row["height"] > 8388608:
                    raise Limit("dimensions")
                video.append(i)
            elif kind == "audio":
                audio += 1
            else:
                raise ValueError()
        if len(video) != 1:
            raise ValueError()
        return video[0], audio
    except (ValueError, KeyError, TypeError, RecursionError):
        raise InvalidMedia("inventory") from None


def _checked(g, job, token):
    need(type(g) is Guard and g.job == job and g.challenge == token and
         uint(g.ceiling, 1, TREE_BYTES) and g.accounting == "aggregate-tree-hard" and
         all(v is True for v in (g.enforced, g.sealed_membership, g.independent_watchdog,
                                  g.isolated_copy, g.no_egress, g.sanitized_runtime, g.tools_pinned)),
         "unverified-boundary")


def decode(source: bytes, grant: dict, request: dict, *, authority: Authority,
           boundary: Boundary, enabled: bool = False) -> Preview:
    need(enabled is True and sys.platform == "darwin", "unsupported")
    need(type(source) is bytes and source, "input")
    if len(source) > MAX_INPUT:
        raise Limit("input-bytes")
    binding = _binding(grant, request, source)
    expires = grant["expires"]
    _ftyp(source)
    t0 = time.monotonic_ns()
    job = Job(secrets.token_hex(16), binding, digest(source), t0 + TIME_NS)

    def authorized():
        now = int(time.time())
        need(0 <= now < expires and authority.allows(binding, now) is True, "permission")
        if not t0 <= time.monotonic_ns() < job.deadline_ns:
            raise Limit("time")

    def guard():
        authorized()
        token = secrets.token_hex(16)
        _checked(boundary.observe(job, token), job, token)

    def run(phase, argv, budget):
        guard()
        out = boundary.invoke(job, phase, argv, source, budget)
        need(type(out) is Output and out.job == job and out.phase == phase, "receipt")
        if out.status in ("time-limit","tree-limit","output-limit"):
            raise Limit(out.status)
        if out.status == "invalid-media":
            raise InvalidMedia("decoder-rejected")
        need(out.status == "ok" and type(out.stdout) is bytes, "decoder-fault")
        if len(out.stdout) > budget:
            raise Limit("output-limit")
        guard()
        return out.stdout

    try:
        authorized()
    except Refused:
        raise
    except Exception:
        raise Refused("authority-unavailable") from None
    try:
        boundary.prepare(job)
        fixed = ("-v","error","-protocol_whitelist","pipe","-f","mov",
                 "-enable_drefs","0","-use_absolute_path","0")
        # No shell, user paths, remote inputs, playlists, or optional fallback.
        probe = ("ffprobe",) + fixed + ("-show_entries",
                 "stream=index,codec_type,codec_name,width,height","-of","json","pipe:0")
        vi, audio = _layout(run("probe", probe, PROBE_LIMIT))
        extract = ("ffmpeg","-nostdin","-xerror") + fixed + ("-threads","1","-i","pipe:0",
                   "-map",f"0:{vi}","-an","-sn","-dn","-filter_threads","1","-vf",
                   f"fps=2,scale={WIDTH}:{HEIGHT}", "-frames:v",str(FRAMES),"-threads","1",
                   "-f","rawvideo","-pix_fmt","rgb24","pipe:1")
        raw = run("frames", extract, FRAMES*FRAME_BYTES)
        if len(raw) == 0 or len(raw) % FRAME_BYTES:
            raise InvalidMedia("incomplete-frame")
        answer = Preview(job.input_sha, audio,
                         tuple(raw[i:i+FRAME_BYTES] for i in range(0,len(raw),FRAME_BYTES)))
    except Refused:
        raise
    except Exception:
        raise Refused("boundary-unavailable") from None
    finally:
        try:
            boundary.close(job)
            token = secrets.token_hex(16)
            end = boundary.ended(job, token)
            if not (type(end) is End and end.job == job and end.challenge == token and
                    end.all_processes_gone is True and end.temporary_data_removed is True):
                raise ValueError()
        except BaseException:
            raise CleanupUnknown("quarantine") from None
    try:
        authorized()
    except Refused:
        raise
    except Exception:
        raise Refused("authority-unavailable") from None
    return answer
