# Public Bridge

**Optional library, off by default.** The public package lets an authorized local application pass HTTP-shaped requests to an injected backend. It is not a hosted API, a personal Dot session or a replacement for MCP. Installing the [Autopilot launcher](../autopilot/install.md) does not install or activate it.

**Live status: NOT_RUN.** The package does not start a listener, sign in, launch a browser or provide a model. A real external client, network transport and clean installation still need separate approval and validation. “Public” describes a package without personal settings, not permission to expose it publicly.

## What a client can request

See the [package README](../../bridge/README.md) for the exact backend contract, errors and limits. This is a subset, not a promise of general SDK compatibility.

| Method and path | Purpose |
| --- | --- |
| `GET /v1/models` | Authenticated discovery. With no backend the list is empty. |
| `POST /v1/chat/completions` | JSON `model` and `messages` with a bound `X-Session-ID` and distinct `X-Request-ID`. |
| `POST /v1/chat/completions/<request_id>/cancel` | Request cancellation in the same authorized session. |

Each handler and its bearer cover **all** configured sessions. Separate trust domains need separate handlers, credentials and backends. Send the bearer credential only in the Authorization header. For completions, use `Content-Type: application/json`. With `stream: true`, `handle` and `handle_http` return **buffered SSE** ending in `[DONE]`. For progressive text deltas opt in explicitly via `stream_http` and an authenticated streaming backend. A local model label confirms neither the provider model nor cost. Do not retry an uncertain submission as a new request or rely on cancellation to undo an external action. Tool execution and delegation are not part of this interface.

### Choose the correct request boundary

Use `handle(method, path, headers, body)` for the strict, trusted dictionary interface shown below. For an approved HTTP adapter use `handle_http(method, path, header_pairs, body)` with a **tuple of unmerged name/value tuples**. Keep duplicates visible so they can be rejected. Supply a literal `127.0.0.1` Host (optionally with a port) and an exact Content-Length for every nonempty body. A Host header alone does not establish a local peer.

For example, the adapter may pass a UTF-8 JSON body such as `{"model":"fixture","messages":[{"role":"user","content":"Hello"}],"stream":true}` with an approved session, fresh request ID and matching configured model. This does not create a model. Common Accept-Encoding preferences are accepted as metadata; responses remain uncompressed. Disable client retries. Neither diagnostic headers nor a retry counter grant permission.

For progressive output use `stream_http(method, path, header_pairs, body, send=callback)` with the same HTTP validation. The first synchronous callback receives status, headers and bytes; later callbacks receive `None, None, bytes`. Return literal True only on successful handoff. The local outcome is an integer; after partial delivery, a non-200 outcome means abandon the stream and reconcile, never send a second response. Only an exact final receipt authorizes stop and `[DONE]`. See [the streaming port contract](../../bridge/README.md#progressive-sse-explicit-in-process-adapter). No provider timing or zero-usage guarantee is implied.

## Install, try and remove separately

These are manual steps for an approved review, not a record of installation. Use a dedicated disposable Python 3.11+ virtual environment, not the current user's global packages or a running service. Prepare the trusted build tools offline. Build from the reviewed `bridge/` source according to its package instructions, or obtain a reviewed local wheel and verify its integrity independently. No wheel is bundled with this guide.

From the activated test environment, replace the path with the absolute path of that verified wheel:

```sh
python -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps /absolute/path/dot_sandbox_bridge-0.1.0-py3-none-any.whl
```

Outside the checkout, run this **in-process** check with the same environment’s `python -I`. It checks that the imported module belongs to the installed distribution rather than the source tree. The fixture token is deliberately fake. Never use it for a service:

```python
from importlib.metadata import distribution
import json
from pathlib import Path
import bridge

dist = distribution("dot-sandbox-bridge")
installed = Path(dist.locate_file("bridge/__init__.py")).resolve(strict=True)
if Path(bridge.__file__).resolve(strict=True) != installed:
    raise RuntimeError("The imported module is not the installed Bridge")

fixture = "a" * 64
app = bridge.create_bridge(token=fixture, backend=None)
status, headers, body = app.handle(
    "GET", "/v1/models", {"Authorization": "Bearer " + fixture}, b""
)
if status != 200 or json.loads(body)["data"] != []:
    raise RuntimeError("Expected empty local model discovery")
if app.handle("GET", "/v1/models", {}, b"")[0] != 401:
    raise RuntimeError("Missing credentials were not refused")
```

This checks only local discovery and a missing credential. It says nothing about a live response, browser permissions or a provider. A separately reviewed host would have to enforce loopback-only access, identity and session binding, timeouts, redaction and credential rotation. Never put a real token in source, shell arguments, screenshots or logs. Keep any account sign-in and plugin selection under user control.

A real acceptance test still needs a separately approved loopback host and external client. Verify ordinary replies, buffered completion with a final `[DONE]`, authentication failures, cancellation, timeout, replay handling and recovery of uncertain requests. Never repeat an external action just to collect evidence.

To remove, reconcile outstanding requests and stop the test application first. In the **same disposable environment**, run:

```sh
python -I -m pip --isolated --disable-pip-version-check uninstall dot-sandbox-bridge
```

Review the removal list before confirming. Verify removal with `python -I -m pip --isolated --disable-pip-version-check show dot-sandbox-bridge` outside the checkout. Expect the package to be absent, not a broken interpreter or package manager. Remove only the test configuration and revoke any dedicated test credential separately. A package uninstall does not remove a browser session, the host’s request ledger, user data or another environment. Keep this integration disabled until it receives its own approval.
