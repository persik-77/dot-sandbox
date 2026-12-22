"""Opt-in Playground guide: an in-memory fixture, not an authorization API."""
from __future__ import annotations

import difflib
import hashlib
import json
import sys
from typing import Sequence, TextIO


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _example() -> tuple[str, str, str]:
    return ("examples/greeting.py", "MESSAGE = 'Hello'\n", "MESSAGE = 'Hello, Playground!'\n")


def _at() -> int:
    return 1700000000  # Synthetic UTC epoch seconds, not the machine clock.


def _grant() -> dict:
    name, before, _ = _example()
    manifest = {name: _sha(before.encode("utf-8"))}
    return dict(owner="example-owner", actor="example-helper", project="playground",
                task="greeting", revision=_sha(_json(manifest).encode("utf-8")),
                expires=_at() + 60, operations=["read", "write"], paths=[name])


def preview_document() -> dict:
    """Synthetic saved-document shape for accepted preview.render/inspect, not show/check."""
    grant = _grant()
    policy = dict(primary=dict(grant=grant, excluded_paths=["private"], instance="fixture-1",
                               current_revision=grant["revision"]),
                  external_context=None, commands=[], network=False,
                  workspace="local-disposable-copy", controls_verified=True,
                  sanitized=True, stop="owner-revoke", stopped=False,
                  limits=dict(wall_seconds=30, cpu_seconds=1, memory_bytes=16777216,
                              max_files=1, max_bytes=1024))
    return dict(schema="dot-permission-preview/0.7.5-v1", previewed_at=_at(),
                alias=grant["project"], policy=policy, unlisted_paths="denied",
                read_paths=list(grant["paths"]), write_paths=list(grant["paths"]),
                ttl_seconds_at_preview=60)


def _request(op: str) -> dict:
    g = _grant()
    return {**{k: g[k] for k in ("owner", "actor", "project", "task", "revision")},
            "path": g["paths"][0], "operation": op}


def _lesson_result(req: dict, now: int, *, controls: bool | None, revoked: bool | None) -> str:
    # Not a real grant checker: only compares against ONE baked-in teaching fixture.
    if controls is not True:
        return "DENY_CONTROLS"
    if revoked is not False:
        return "DENY_REVOKED_OR_UNKNOWN"
    grant = _grant()
    if type(now) is not int or not _at() <= now < grant["expires"]:
        return "DENY_TIME"
    shape = _request("read")
    if type(req) is not dict or req.keys() != shape.keys() or any(
            type(v) is not str for v in req.values()):
        return "DENY_INPUT"
    if any(req[k] != grant[k] for k in ("owner", "actor", "project", "task", "revision")):
        return "DENY_BINDING"
    if req["operation"] not in grant["operations"] or req["path"] not in grant["paths"]:
        return "DENY_SCOPE"
    return "FIXTURE_MATCH"


def demo() -> dict:
    """Build fresh deterministic data; never load policy, source, paths or approvals from a caller."""
    preview = preview_document()
    req = _request("read")
    at = _at()
    cases = (
        ("listed-read", req, at, True, False),
        ("listed-write-on-copy", _request("write"), at, True, False),
        ("unlisted-read", {**req, "path": "notes.txt"}, at, True, False),
        ("secondary-without-grant", {**req, "project": "second-example"}, at, True, False),
        ("expired-at-boundary", req, at + 60, True, False),
        ("unknown-controls", req, at, None, False),
        ("revoked", req, at, True, True),
    )
    outcomes = {label: _lesson_result(r, t, controls=c, revoked=v)
                for label, r, t, c, v in cases}
    name, before, after = _example()
    original = {name: before}
    disposable = dict(original)
    if outcomes["listed-write-on-copy"] != "FIXTURE_MATCH":
        raise RuntimeError("Built-in example out of scope.")
    disposable[name] = after
    patch = "".join(difflib.unified_diff(original[name].splitlines(True),
                                         disposable[name].splitlines(True),
                                         fromfile="a/" + name, tofile="b/" + name))
    return dict(mode="SYNTHETIC_OFFLINE", preview=preview,
                preview_sha256=_sha(_json(preview).encode("utf-8")), cases=outcomes,
                proposal=dict(path=name, before_sha256=_sha(original[name].encode("utf-8")),
                              after_sha256=_sha(disposable[name].encode("utf-8")),
                              diff=patch, status="UNVERIFIED", tests="NOT_RUN",
                              applied_to_original=False),
                owner_approval="NONE", live_actions=0)


def _chapters(data: dict) -> tuple[str, ...]:
    g = data["preview"]["policy"]["primary"]["grant"]
    cases = data["cases"]
    p = data["proposal"]
    return (
        "1. Inspect the example\n"
        f"Read the synthetic grant: {g['actor']} may model read/write on {g['paths'][0]} "
        f"for {g['task']} in {g['project']}. The window is 60 synthetic seconds. "
        "No network or commands. The original is never opened.\n"
        f"Preview fingerprint (not permission): {data['preview_sha256']}",
        "2. Predict which requests match\n"
        "Would the same actor be allowed to read notes.txt or a second project? "
        "Compare your prediction with the fixture:\n"
        + "\n".join(f"{key}: {value}" for key, value in cases.items()) +
        "\nA second project needs its own read-only grant. Unknown controls mean stop.",
        "3. Read the proposal\n"
        "Only a dictionary copy changed. Compare the old and new lines:\n"
        + p["diff"] + f"Before: {p['before_sha256']}\nAfter: {p['after_sha256']}\n"
        "UNVERIFIED: tests NOT_RUN. Matching source bytes are not test evidence.",
        "4. Stop without applying\n"
        "At expiry or on revocation the fixture refuses the request. No owner approval "
        "was requested or created. Ending this process discards the example. "
        "This models neither restart-safe revocation nor a real isolation boundary.",
    )


def main(argv: Sequence[str] | None = None, *, stdout: TextIO | None = None,
         stderr: TextIO | None = None) -> int:
    args = tuple(sys.argv[1:] if argv is None else argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    usage = "guides.py demo [--json] | tutorial [1|2|3|4] | preview-json"
    if args in ((), ("-h",), ("--help",)):
        print(usage, file=out)
    elif args == ("preview-json",):
        print(_json(preview_document()), file=out)
    elif args == ("demo", "--json"):
        print(_json(demo()), file=out)
    elif args in (("tutorial",), ("demo",)):
        print("Offline Playground (synthetic; not approval)\n\n" +
              "\n\n".join(_chapters(demo())), file=out)
    elif len(args) == 2 and args[0] == "tutorial" and args[1] in ("1", "2", "3", "4"):
        print("Offline Playground (synthetic; not approval)\n\n" +
              _chapters(demo())[int(args[1]) - 1], file=out)
    else:
        print("Unsupported option. " + usage, file=err)  # Do not echo arbitrary input.
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
