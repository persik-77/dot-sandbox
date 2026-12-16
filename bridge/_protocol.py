"""Closed HTTP subset. The caller supplies already-framed local requests."""

import hashlib
import hmac
import json
import re
import time


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
TOKEN = re.compile(r"[a-f0-9]{64}")
LIMIT = 256 * 1024
MODELS = "/v1/models"
CHAT = "/v1/chat/completions"
CANCEL = re.compile(CHAT + r"/(" + ID.pattern + r")/cancel")
_FIELDS = frozenset({
    "authorization", "host", "content-type", "content-length", "accept",
    "x-session-id", "x-request-id", "user-agent", "connection",
})


class Problem(Exception):
    """Only operator-defined messages may reach this envelope."""

    def __init__(self, status, code, message, **headers):
        super().__init__(message)
        self.status = status
        self.code = code
        self.headers = headers


def identifier(value):
    return type(value) is str and ID.fullmatch(value) is not None


def _json(obj):
    # ASCII escapes keep embedded newlines and line separators inside SSE data.
    return json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("ascii")


def response(status, data, **extra):
    stream = type(data) is bytes
    body = data if stream else _json(data)
    headers = {
        "Content-Type": "text/event-stream" if stream else "application/json",
        "Content-Length": str(len(body)), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", **extra,
    }
    return status, headers, body


def error(problem):
    status = problem.status
    category = "authentication_error" if status == 401 else (
        "server_error" if status >= 500 else "invalid_request_error")
    return response(status, {"error": {
        "message": str(problem), "type": category, "code": problem.code, "param": None,
    }}, **problem.headers)


def _unauthorized():
    return Problem(401, "unauthorized", "Local authorization required.",
                   **{"WWW-Authenticate": "Bearer"})


_CLIENT_METADATA = frozenset({
    "x-stainless-lang", "x-stainless-package-version", "x-stainless-os",
    "x-stainless-arch", "x-stainless-runtime", "x-stainless-runtime-version",
    "x-stainless-async", "x-stainless-read-timeout",
})


def _client_fields(fields):
    # Negotiation and diagnostics carry no authority. Never decode compressed
    # bodies or forward these fields. Identity must remain acceptable.
    if "host" not in fields:
        raise Problem(400, "host", "Missing loopback host.")
    encodings = fields.pop("accept-encoding", "identity").lower().split(",")
    if len(encodings) > 5 or any(
            item.strip() not in ("identity", "gzip", "deflate", "br", "zstd")
            for item in encodings):
        raise Problem(400, "encoding", "Unsupported response encoding preference.")
    if fields.pop("x-stainless-retry-count", "0") != "0":
        raise Problem(409, "retry", "Automatic retries are not accepted.")
    for name in _CLIENT_METADATA:
        fields.pop(name, None)


def authenticate(headers, key_digest, *, http=False):
    if type(headers) is not (tuple if http else dict) or not 1 <= len(headers) <= 32:
        raise _unauthorized()
    normalized = {}
    remaining = 8192
    for pair in (headers if http else headers.items()):
        if type(pair) is not tuple or len(pair) != 2:
            raise _unauthorized()
        key, value = pair
        if (type(key) is not str or type(value) is not str or not key or
                len(key) + len(value) > remaining or not key.isascii() or
                not value.isascii() or not key.isprintable() or not value.isprintable()):
            raise _unauthorized()
        name = key.lower()
        if name in normalized:
            raise _unauthorized()
        remaining -= len(key) + len(value)
        normalized[name] = value
    raw = normalized.pop("authorization", "")
    if (raw[:7].lower() != "bearer " or TOKEN.fullmatch(raw[7:]) is None or
            not hmac.compare_digest(hashlib.sha256(raw[7:].encode("ascii")).digest(), key_digest)):
        raise _unauthorized()
    if http:
        _client_fields(normalized)
    if normalized.keys() - _FIELDS:
        raise Problem(400, "headers", "Unsupported request headers.")
    if "connection" in normalized and normalized["connection"].lower() not in ("close", "keep-alive"):
        raise Problem(400, "connection", "Unsupported connection option.")
    if "host" in normalized:
        match = re.fullmatch(r"127\.0\.0\.1(?::([1-9][0-9]{0,4}))?", normalized["host"])
        if not match or (match[1] and int(match[1]) > 65535):
            raise Problem(403, "host", "Only the loopback host is supported.")
    # The handler checks for accidental reuse within this request only.
    # Never retain the bearer in the handler, request record or backend.
    return normalized, raw[7:]


def route(method, path, headers, body):
    if (type(method) is not str or len(method) > 16 or type(path) is not str
            or len(path) > 256 or type(body) is not bytes):
        raise Problem(400, "request", "Malformed request.")
    if len(body) > LIMIT:
        raise Problem(413, "body_size", "Request body exceeds 256 KiB.")
    if headers.get("content-length", str(len(body))) != str(len(body)):
        raise Problem(400, "length", "Content length mismatch.")
    cancel = CANCEL.fullmatch(path)
    if path not in (MODELS, CHAT) and not cancel:
        raise Problem(404, "not_found", "Unknown route.")
    required = "GET" if path == MODELS else "POST"
    if method != required:
        raise Problem(405, "method", "Method not allowed.", Allow=required)
    if path != CHAT and body:
        raise Problem(400, "body", "This route requires an empty body.")
    if path == MODELS:
        return None, None
    sid, rid = headers.get("x-session-id"), headers.get("x-request-id")
    if cancel:
        if rid is not None and rid != cancel[1]:
            raise Problem(400, "request_id", "Conflicting request identifiers.")
        rid = cancel[1]
    elif not re.fullmatch(r'application/json(?: *; *charset=(?:utf-8|"utf-8"))?',
                          headers.get("content-type", "").lower()):
        raise Problem(415, "media_type", "Expected application/json in UTF-8.")
    if not identifier(sid) or not identifier(rid):
        raise Problem(400, "identity", "Session and request identifiers are required.")
    return sid, rid


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError
    return record


def _no_number(_):
    raise ValueError


def valid_text(value):
    return (type(value) is str and 0 < len(value) <= LIMIT and "\x00" not in value
            and bool(value.strip()) and len(value.encode("utf-8")) <= LIMIT)


def parse(body):
    """Only a text transcript ending in a user turn; never interpret content."""
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_no_number, parse_float=_no_number, parse_int=_no_number)
        if (type(data) is not dict or data.keys() - {"messages", "model", "stream"}
                or not identifier(data.get("model")) or type(data.get("stream", False)) is not bool
                or type(data.get("messages")) is not list or not 1 <= len(data["messages"]) <= 128):
            raise ValueError
        expected = "user"
        messages = []
        for i, item in enumerate(data["messages"]):
            if (type(item) is not dict or item.keys() != {"role", "content"}
                    or not valid_text(item["content"])):
                raise ValueError
            role = item["role"]
            if not (i == 0 and role == "system"):
                if role != expected:
                    raise ValueError
                expected = "assistant" if role == "user" else "user"
            messages.append((role, item["content"]))
        if expected != "assistant":
            raise ValueError
        return data["model"], tuple(messages), data.get("stream", False)
    except (ValueError, RecursionError):
        raise Problem(400, "messages", "Invalid or unsupported text completion.") from None


def models(names):
    return response(200, {
        "object": "list", "data": [
            {"id": name, "object": "model", "created": 0, "owned_by": "local"}
            for name in sorted(names)
        ],
    })


def identity(request_id, model):
    return {"id": "chatcmpl-" + request_id, "created": int(time.time()), "model": model}


def chunk(base, delta, reason=None):
    item = {**base, "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
    return b"data: " + _json(item) + b"\n\n"


def finish(base):
    return chunk(base, {}, "stop") + b"data: [DONE]\n\n"


def completion(request_id, model, content, stream):
    base = identity(request_id, model)
    message = {"role": "assistant", "content": content}
    if not stream:
        return response(200, {
            **base, "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        })
    # Buffered framing only. Do not start a stream until the full reply is valid.
    return response(200, chunk(base, {"role": "assistant"})
                    + chunk(base, {"content": content}) + finish(base))
