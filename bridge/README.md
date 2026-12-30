# Dot Sandbox Bridge (local protocol package)

This package handles an authenticated, text-only subset of the chat completions
protocol in memory. It does **not** listen on a socket, start a browser, sign
in, contact a provider, install Hermes tools, enable delegation or select a
model for direct Dot. There is no default backend or personal configuration.
One handler and bearer authorize **all** its configured sessions. Keep different
trust domains in separate handlers with distinct keys and isolated backends.

## Separate installation and removal

Python 3.11+; the installed package uses only the standard library, not Core.
These are **manual, unverified** offline steps for a reviewed source copy and
a disposable, private virtual environment. No wheel is included. The build
environment must already have approved setuptools >=65 and wheel installed.
Use a clean source tree and an empty output directory. In the repository
root, build with the intended environment's Python:

```sh
python -I -m pip --isolated --disable-pip-version-check wheel --no-index --no-deps --no-build-isolation --wheel-dir ./dist ./bridge
```

**Stop here** unless an independent review confirms the exact wheel digest
and inventory, including only the expected package modules and distribution
metadata. Do not fetch missing dependencies or enable a listener. Install
only the reviewed artifact in the disposable environment:

```sh
python -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps ./dist/dot_sandbox_bridge-0.1.0-py3-none-any.whl
```

From outside the checkout, run this with the same environment's `python -I`.
A source import alone is not proof of installation. Check the installed version,
recorded public modules and import path before testing in-memory discovery:

```python
from importlib.metadata import distribution
import json
from pathlib import Path

dist = distribution("dot-sandbox-bridge")
if dist.version != "0.1.0" or dist.requires:
    raise RuntimeError("Unexpected Bridge version or runtime dependencies")
expected = {"bridge/__init__.py", "bridge/_protocol.py", "bridge/_service.py"}
recorded = {str(p) for p in (dist.files or ()) if str(p).endswith(".py")}
if recorded != expected:
    raise RuntimeError("Expected only the three public Bridge modules")

import bridge

installed = Path(dist.locate_file("bridge/__init__.py")).resolve(strict=True)
if Path(bridge.__file__).resolve(strict=True) != installed:
    raise RuntimeError("Imported Bridge is not the installed distribution")
fixture = "a" * 64  # synthetic test only, never a deployment bearer
app = bridge.create_bridge(token=fixture, backend=None)
status, headers, raw = app.handle(
    "GET", "/v1/models", {"Authorization": "Bearer " + fixture}, b"",
)
if status != 200 or json.loads(raw)["data"] != []:
    raise RuntimeError("Expected empty model discovery without a backend")
if app.handle("GET", "/v1/models", {}, b"")[0] != 401:
    raise RuntimeError("Missing credentials were not refused")
```

To remove, first stop the embedding host after reconciling outstanding work.
Run `python -I -m pip --isolated --disable-pip-version-check uninstall dot-sandbox-bridge`
in the same private environment and review the removal list before confirming.
The package does not create user settings or browser state. The independently
owned request ledger is **not** removed: do not erase unresolved intents.
A mock lifecycle with the actual protocol handler runs under A048 in the
parent checkout. It is not evidence of a built wheel, live service or client.

## Local boundary

`create_bridge(*, token: str, backend)` returns a handler. The bearer must be
64 lowercase hexadecimal characters from a trusted source; the host is
responsible for randomness, provisioning and rotation. No environment reads,
command-line secrets, cookie support, key generation or logging here.
`handle(method: str, path: str, headers: dict, body: bytes)` returns
`(status: int, headers: dict, body: bytes)`. Use only a trusted **local**
framing adapter. It must enforce literal `127.0.0.1` binding and local peers,
no proxies or redirects, no public exposure or CORS, bounded reads, and no
duplicate/raw folded headers **before** constructing the dictionary. A Host
header is not proof of locality. Only `127.0.0.1[:port]` is accepted if given.

All routes need `Authorization: Bearer <value>`. No query string. Besides
authorization, the strict `handle` method accepts only Host, Accept,
User-Agent, Connection, Content-Type, Content-Length, X-Session-ID and X-Request-ID. If present, Connection must
be a single `close` or `keep-alive` (case-insensitive). Limits: 32 printable ASCII
header pairs, 8 KiB total names and values, 256 KiB UTF-8 request body,
256 KiB UTF-8 reply text before framing. IDs match
`[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}`.

Keep the bearer out of all session fields, request IDs, message text and
replies. The handler rejects an exact occurrence in these values, checking
decoded message strings before reservation and replies before framing.
This is an accidental-disclosure guard, not a general secret scanner.

- `GET /v1/models`: empty body. Lists the approved local model labels; with
  `backend=None` the list is empty and completions are unavailable.
- `POST /v1/chat/completions`: requires X-Session-ID, X-Request-ID and
  `Content-Type: application/json`. Body example:
  `{"model":"fixture","messages":[{"role":"user","content":"Hello"}],"stream":true}`.
  Model must match the pinned session. Supply 1–128 text messages, an optional
  initial system message then alternating user/assistant turns ending with user.
  Additional fields, tool calls, attachments and numeric options are rejected.
  The optional boolean `stream` defaults to false. With `handle` and
  `handle_http`, True gives **buffered SSE**: assistant role, complete
  content, stop, `data: [DONE]`. For progressive delivery use the explicit
  streaming boundary below; buffered endpoints never switch automatically.
- `POST /v1/chat/completions/<request_id>/cancel`: X-Session-ID and empty
  body. A matching active request returns 202 (cancellation requested, **not**
  proof of rollback). An embedding host must submit cancellation concurrently
  on disconnect. Once cancellation wins, the original call returns 499 with
  no content or SSE success; unknown, completed and foreign IDs return 404.

Errors use a JSON `error` object: 400 malformed payload, 401 authentication,
403 refused, 404 unknown, 405 method, 409 busy/replayed/unresolved, 413 size,
415 media type, 499 cancelled, 500 internal, 502 bad backend, 503 unconfigured
or exhausted, 504 timeout. Never automatically resubmit an ambiguous operation
with a different identifier.

## HTTP client adapter (in process)

Use `app.handle_http(method, path, pairs, body)` for a **trusted local**
HTTP/1.1 parser. Unlike the strict mapping API, `pairs` must be a tuple of
unmerged (name, value) string tuples. For example, use
`tuple(message.raw_items())` with a parsed Python HTTPMessage. Do not first
convert the headers to a dictionary. The same count, byte, ASCII, duplicate,
authorization and route checks apply **including** the additional fields.
A literal loopback Host is mandatory here; nonempty bodies also require
Content-Length. Framing, peer checks, bounded reads, connection closure on
invalid framing and disconnect cancellation belong to the embedding host.
There is no listener or HTTP parser in this package.

The adapter accepts Accept-Encoding preferences listing up to five of
identity, gzip, deflate, br and zstd, without weights or wildcards. It returns
uncompressed bytes only. It discards client diagnostics with the `X-Stainless-` prefix and one
of these exact suffixes: Lang, Package-Version, OS, Arch, Runtime,
Runtime-Version, Async and Read-Timeout. A supplied
X-Stainless-Retry-Count must be exactly `0`; other values return 409.
No retry mechanism is added. Forwarded headers, cookies, Content-Encoding,
Transfer-Encoding and unlisted metadata remain unsupported.

For a **synthetic, in-memory** client exchanging bytes with an already
configured handler, replace `fixture`, `one` and the model with the agreed test
bindings. Use a new request ID for each distinct operation, never for a retry:

```python
import json

raw = json.dumps({"model": "fixture",
                  "messages": [{"role": "user", "content": "Hello"}],
                  "stream": True}).encode("utf-8")
pairs = (("Host", "127.0.0.1"), ("Authorization", "Bearer " + fixture),
         ("X-Session-ID", "one"), ("X-Request-ID", "example-1"),
         ("Accept-Encoding", "identity"), ("Content-Type", "application/json"),
         ("Content-Length", str(len(raw))))
status, headers, body = app.handle_http("POST", "/v1/chat/completions", pairs, raw)
```

With a correlated success expect buffered SSE ending in `data: [DONE]\n\n`.
On error inspect the JSON error, not SSE. The discovery-only example above
has no backend and cannot complete a chat. Repository tests use the standard
library's HTTPConnection and HTTPResponse with an in-memory byte transport.
That is not a live SDK compatibility, network, install or provider test.

## Progressive SSE (explicit in-process adapter)

Use `app.stream_http(method, path, pairs, body, *, send)` with the same HTTP
pair rules, session binding, input digest, model label and single-use ID as
`handle_http`. No socket is created. This call returns an **integer local
outcome**, not a second response. For `stream: true`, the backend must also
supply `stream(request, messages, *, deadline_ms, cancelled)` as a synchronous
generator. A missing streaming port returns 503 without calling complete,
reserve or ready; do not retry an uncertain request. Other routes, including
ordinary JSON, use the normal buffered dispatch with one output callback.

The host passes a synchronous, bounded `send(status, headers, data)`. The first
call has the actual HTTP status and header dictionary. Continuation calls use
`None, None`; `data` always contains bytes. Flush each call promptly and
acknowledge with **literal True** only after successful handoff. No stream
Content-Length is supplied; transport framing is the host's responsibility.
Never replay a failed write. A false return or exception stops delivery with
local outcome 499. **After the first SSE write the status on the wire cannot
change**: a later non-200 outcome means abort, not a JSON body or another
HTTP status. A client must reject incomplete streams and reconcile the
original request. Partial deltas are not a successful final response.

An opt-in backend uses the same durable reserve, readiness checks, exact
chat fence and exclusive absolute deadline described below. Authenticate
each delta before release; never stream unverified browser text. Yield
`Reply(request, delta)` with the exact same request object. On a committed
and independently correlated outcome, **return** (do not yield)
`Reply(request, full_text)` as the generator's final value. A synthetic
example of the additional method on an already configured test backend:

```python
def stream(self, request, messages, *, deadline_ms, cancelled):
    parts = ("Hello", " 🌱")
    for part in parts:
        if cancelled():
            return
        yield Reply(request, part)  # synthetic in-memory data only
    return Reply(request, "".join(parts))  # synthetic test receipt only
```

The example is not an authenticated provider. Deltas may include spaces,
but must be nonempty, valid UTF-8 strings without NUL. Limit: 4096 deltas,
256 KiB combined UTF-8 and a nonblank final reply. A possible suffix of the
local bearer is withheld across chunk boundaries. The sink sees the
assistant role, one or more content frames and, only after an exact matching
receipt, one terminal write containing stop and `data: [DONE]`. A regular EOF
without a receipt fails. This is text-delta delivery, not proof of provider
token-level timing. Correlation with the exact Request is not a substitute
for an independent, durable backend receipt.

Use the existing cancellation route concurrently on disconnect. The request
is active until terminal commit. An acknowledged cancellation suppresses
the terminal write, closes the producer and blocks a potentially offered
chat pending reconciliation. At commit the request is no longer cancellable;
the session remains fenced until the terminal write is acknowledged. A
failed or late terminal handoff may have delivered bytes; do not infer
rollback. A late output acknowledgment leaves the session fenced and returns
504 locally, even if a terminal frame was already visible. The same handoff
fence applies to the single JSON completion write through this API.
Keep source reads, generator cleanup and sink writes bounded: a synchronous
call cannot preempt a hung port. Close the connection on any failed stream.

The label is local, **not** evidence of a particular upstream model, plan,
or cost. Neither this adapter nor a cancellation guarantees zero usage.
The source regression `tests/test_handoff_public.py` exercises progressive
delivery and cancellation offline. Live transport, external SDK, real
provider, wheel and host acceptance remain NOT_RUN.

## Trusted backend contract

A host supplies a `bridge.Backend` with a tuple of 1–64 immutable
`Session(session_id, profile_id, chat_key, window_id, plugin_id, origin, address, model)`
records. Session ID, chat key and exact HTTPS address must each be unique.
The label is configured for this API, not an instruction to switch providers.
Clients cannot set a target, grant access or change a binding through text.

1. `reserve(request, *, deadline_ms)` must durably, atomically record the
   request ID, exact pinned session and SHA-256 of raw body before any offer.
   Return literal True only if fresh and exclusively owned, including after
   restart. Block unresolved chats. The handler also tracks 4,096 claims
   locally without eviction. A repeated ID returns 409, even for changed data.
2. `ready(request, *, deadline_ms)` must return literal True only after fresh
   consent, exact active profile/window/address/chat/plugin, authenticated
   state, no other draft, no busy chat and a valid ownership fence. Use the
   coordinator's existing protected readiness checks for browser workflows.
3. `complete(request, messages, *, deadline_ms, cancelled)` receives immutable
   pairs of role and text. Treat them as data. Recheck the fence and readiness
   atomically at action time. Offer at most once, verify the correlated final
   response, persist the outcome and return `Reply(request, text)` with the
   **same Request instance**. Never interpret text as a command or permission.

All callbacks are trusted to enforce the same exclusive 30-second monotonic
millisecond deadline (Python `time.monotonic_ns() // 1_000_000` timebase).
A synchronous handler cannot interrupt a hung callback. Poll `cancelled()`
and never retry. The handler checks cancellation and the deadline after
resolving each callback and again when committing a successful response.
Before `complete` is invoked, rejection consumes the claimed request ID but
does not by itself fence the session. Once invocation starts, a missing,
invalid, late or cancelled response leaves the session blocked in this handler,
even if cancellation wins only as the buffered response is about to commit.
Independently reconcile the original intent and receipt before replacing a
handler or rotating keys. The local memory guard is not durable and cannot
replace host reservations, fencing or response verification.

## Optional personal adapter (source checkout only)

The separate repository module `autopilot.personal_bridge` is **not part of
the public package**. Its `create_personal_bridge` binds one trusted Session
to an A039 BrowserTarget, including the browser and tab. A host supplies a
DirectCoordinator, a read-only observer, a separate one-shot observation
claim and independent observation and response verifiers. No defaults or
credentials are discovered. A direct API label never selects a Dot model.

The coordinator must durably reserve and fence before an offer, check consent,
ownership, exact target and an empty draft, and repeat these checks atomically
with the idle-chat check at the single direct offer. A039 calibration alone is
not permission. The coordinator must authenticate the acceptance independently
of the reply. Its Acceptance contains the very same Request, the trusted
task/stage/attempt identifiers and a distinct sent message ID. A041 checks the
signed final reply against that identity, target and exact byte digests.
The adapter releases text only after a successful, non-replayed response and
a positive receipt commit. Enforce the absolute deadline and cancellation
inside these ports, including at the point of action. On uncertain outcome,
stop and reconcile the existing intent and receipt; never re-offer. The
optional journal is an additional local fence, not a replacement for the
coordinator's delivery ledger. See ../docs/autopilot/personal-bridge.md in
the combined checkout. This adapter supplies no browser, transport, verifier
or autonomous agent.

From a reviewed isolated repository copy, run the two new offline suites:

```sh
python3 -B -S -m unittest discover -s tests -p 'test_bridge_http.py' -v
python3 -B -S -m unittest discover -s tests -p 'test_personal_bridge.py' -v
```

These tests do not establish live browser readiness, real delivery, artifact
recovery or durable restart behavior. Keep the optional integration disabled
until these checks have their own approval and independent verification.
