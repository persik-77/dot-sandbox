"""Explicit, transport-free composition of Hermes schema, stream and consent gates.

This is not a Hermes installation or a provider. The operator supplies a
trusted, deadline-enforcing adapter. There is no tool registry or fallback.
"""
import json
import re
from threading import Event, Lock
from typing import Protocol

from autopilot import tool_schemas, tool_stream, tool_rounds, permission_gate

__all__ = ("CompletionVerifier", "HermesAdapter", "HermesTools")


class CompletionVerifier(Protocol):
    """The host binds these exact bytes to the active chat and upstream turn.

    The proof is host metadata, not a provider field. The adapter enforces its
    own deadline and checks freshness, authorization and cancellation. The
    response's model label is not evidence of origin.
    """

    def verify_completion(self, *, session_id: str, request_id: str, draft_id: str,
                          round_number: int, response_id: str, payload: bytes,
                          proof: bytes) -> bool: ...


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _assistant_message(payload: bytes, response_id: str) -> dict:
    """Strict, single-choice Chat Completions subset; no text interpretation."""
    try:
        body = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique)
        # Reject non-finite numbers and invalid Unicode even in metadata.
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError, OverflowError):
        raise tool_rounds.RoundError("invalid completion JSON") from None
    if (type(body) is not dict or body.get("id") != response_id
            or body.get("object") != "chat.completion"
            or body.keys() - {"id", "object", "model", "created", "choices", "usage",
                              "service_tier", "system_fingerprint"}):
        raise tool_rounds.RoundConflict("unexpected completion or response ID")
    choices = body.get("choices")
    if type(choices) is not list or len(choices) != 1:
        raise tool_rounds.RoundError("expected one completion choice")
    choice = choices[0]
    if (type(choice) is not dict or type(choice.get("index")) is not int
            or choice["index"] != 0
            or choice.keys() - {"index", "finish_reason", "message", "logprobs"}):
        raise tool_rounds.RoundError("unexpected completion choice")
    message = choice.get("message")
    if (type(message) is not dict or message.get("role") != "assistant"
            or message.keys() - {"role", "content", "tool_calls", "refusal",
                                 "annotations", "audio", "function_call"}
            or message.get("refusal") is not None
            or message.get("annotations") not in (None, [])
            or message.get("function_call") is not None or message.get("audio") is not None):
        raise tool_rounds.RoundRefused("unsupported or refused completion")
    calls = message.get("tool_calls")
    if calls is not None and type(calls) is not list:
        raise tool_rounds.RoundError("invalid tool call array")
    if choice.get("finish_reason") != ("tool_calls" if calls else "stop"):
        raise tool_rounds.RoundError("incomplete or inconsistent completion")
    # Keep argument strings byte-for-byte; the existing A049/51/52 checks
    # still apply to the entire batch before any host operation.
    return {k: v for k, v in message.items() if k in ("role", "content", "tool_calls")}


class HermesAdapter(permission_gate.HermesHost, Protocol):
    """In addition to per-call authority, bind each round to the active draft.

    Authorize the complete batch before any dispatch. Atomically reserve the
    request/round and request-scoped IDs. reserve_once separately consumes each
    session-scoped ID at the A052 gate. Attest and verify the exact ordered
    messages and batch binding. All durable records and policy stay at Hermes.
    """

    def authorize_round(self, draft_id: str, batch: tool_rounds.ToolRound) -> bool: ...
    def reserve_round(self, draft_id: str, batch: tool_rounds.ToolRound) -> bool: ...
    def attest_round(self, draft_id: str, batch: tool_rounds.ToolRound,
                     messages: list[dict]) -> str: ...
    def verify_round(self, draft_id: str, batch: tool_rounds.ToolRound, receipt: dict) -> bool: ...


class _Port:
    """Only ToolRounds can open a round. A grant is never synthesized here."""

    def __init__(self, host, session, draft, stop):
        self.host = host
        self.session = session
        self.draft = draft
        self.stop = stop
        self.gate = permission_gate.HermesGate(self, session_id=session, draft_id=draft, enabled=True)
        self.catalog = None

    def _active(self):
        if self.stop.is_set():
            raise tool_rounds.RoundCancelled("tool request cancelled")

    def authorize(self, batch):
        self._active()
        # Validate before even asking the host. Preserve exact wire argument
        # bytes for both A051's round digest and A052's permission decision.
        tool_schemas.validate_tool_calls([call.wire() for call in batch.calls],
                                 self.catalog, enabled=True)
        return self.host.authorize_round(self.draft, batch)

    def reserve(self, batch):
        self._active()
        return self.host.reserve_round(self.draft, batch)

    def responses(self, batch):
        messages = []
        for call in batch.calls:
            self._active()
            receipt = self.gate.submit(call.wire(), session_id=self.session, draft_id=self.draft)
            messages.append({"role": "tool", "tool_call_id": call.tool_call_id,
                             "content": receipt.content})
        self._active()
        signature = self.host.attest_round(self.draft, batch, [m.copy() for m in messages])
        return {**batch.binding(), "messages": messages, "signature": signature}

    def verify(self, batch, receipt):
        self._active()
        return self.host.verify_round(self.draft, batch, receipt)

    def reserve_once(self, request):
        self._active()
        return self.host.reserve_once(request)

    def review(self, request):
        self._active()
        return self.host.review(request)

    def verify_signature(self, request, decision):
        self._active()
        return self.host.verify_signature(request, decision)

    def dispatch_once(self, request, decision):
        self._active()
        # The host must also check revocation and cancellation at use.
        return self.host.dispatch_once(request, decision)


class _Stream:
    """Stop reading or verifying further frames when the owner cancels."""

    def __init__(self, adapter, stop):
        self._adapter = adapter
        self._stop = stop

    def read(self):
        if self._stop.is_set():
            raise PermissionError
        return self._adapter.read()

    def verify(self, response_id, frame):
        if self._stop.is_set():
            return False
        return self._adapter.verify(response_id, frame)


class HermesTools:
    """One explicitly enabled, draft-bound request. No implicit retries.

    A failed round is terminal. Reconcile any pending intent with the host;
    an earlier call may have succeeded even when the batch has no receipt.
    """

    def __init__(self, *, session_id: str, request_id: str, draft_id: str,
                 host: HermesAdapter, catalog: bytes, catalog_draft_id: str,
                 signature: bytes, verifier: tool_schemas.CatalogVerifier, timeout_ms: int,
                 enabled: bool = False, max_rounds: int = 4, max_calls: int = 32):
        if enabled is not True:
            raise tool_schemas.ToolRefused("Hermes tools require explicit opt-in")
        self._stop = Event()
        self._turn = Lock()
        port = _Port(host, session_id, draft_id, self._stop)
        self._rounds = tool_rounds.ToolRounds(session_id, request_id, enabled=True, port=port,
                                       max_calls=max_calls, max_rounds=max_rounds)
        required = ("authorize_round", "reserve_round", "attest_round", "verify_round",
                    "reserve_once", "review", "verify_signature", "dispatch_once")
        try:
            complete = all(callable(getattr(host, name, None)) for name in required)
        except Exception:
            complete = False
        if not complete:
            raise tool_rounds.RoundRefused("a complete trusted Hermes adapter is required")
        port.catalog = tool_schemas.validate_signed_tools(
            catalog, draft_id=catalog_draft_id, expected_draft_id=draft_id,
            signature=signature, verifier=verifier, timeout_ms=timeout_ms, enabled=True,
        )

        self._catalog = port.catalog
        self._session_id, self._request_id, self._draft_id = session_id, request_id, draft_id
        self._max_rounds, self._max_calls = max_rounds, max_calls
        self._prompt = None
        self._completion_ids = set()

    @property
    def state(self):
        return self._rounds.state

    @property
    def history(self):
        return self._rounds.history

    @property
    def pending(self):
        return self._rounds.pending

    def cancel(self):
        """Suppress later callbacks and late replies; does not undo a dispatch."""
        self._stop.set()
        self._rounds.cancel()

    def _ready(self):
        if self._stop.is_set():
            raise tool_rounds.RoundCancelled("tool request cancelled")
        if self.state != "READY":
            raise tool_rounds.RoundConflict("request closed")

    def encode_request(self, *, model: str, user_text: str) -> bytes:
        """Encode a private, non-streaming request. Never send or grant access.

        Start before the first turn and keep the same text and label throughout.
        Only this session's verified history and signed catalog are available.
        The caller must enforce private routing, purpose and cost limits.
        """
        if not self._turn.acquire(blocking=False):
            raise tool_rounds.RoundConflict("request busy")
        try:
            self._ready()
            if (type(model) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", model)
                    or type(user_text) is not str or not 1 <= len(user_text) <= 65536
                    or not user_text.strip()):
                raise tool_rounds.RoundError("invalid model label or user text")
            history = self.history
            if ((self._prompt is None and history)
                    or (self._prompt is not None and self._prompt != (model, user_text))):
                raise tool_rounds.RoundConflict("request origin changed")
            exhausted = (self._rounds.rounds >= self._max_rounds
                         or sum(row["role"] == "tool" for row in history) >= self._max_calls)
            body = {"model": model, "stream": False, "tools": self._catalog,
                    "tool_choice": "none" if exhausted else "auto",
                    "messages": [{"role": "user", "content": user_text}, *history]}
            try:
                if len(user_text.encode("utf-8")) > 65536:
                    raise tool_rounds.RoundError("user text too long")
                wire = json.dumps(body, ensure_ascii=False, allow_nan=False,
                                  separators=(",", ":")).encode("utf-8")
            except UnicodeError:
                raise tool_rounds.RoundError("invalid UTF-8 input") from None
            if len(wire) > 8 * 1024 * 1024:
                raise tool_rounds.RoundRefused("request byte limit exceeded")
            self._ready()
            self._prompt = (model, user_text)
            return wire
        finally:
            self._turn.release()

    def step_completion(self, payload: bytes, *, response_id: str, proof: bytes,
                        verifier: CompletionVerifier) -> list[dict]:
        """Authenticate one complete response and return just its verified block.

        The trusted caller supplies the expected ID, verifier and proof out of
        band. Never derive them from the untrusted payload. A failed envelope
        closes the request. An ambiguous dispatch still leaves pending intact.
        """
        if not self._turn.acquire(blocking=False):
            raise tool_rounds.RoundConflict("request busy")
        try:
            self._ready()
            try:
                if (type(payload) is not bytes or not 1 <= len(payload) <= 2 * 1024 * 1024
                        or type(proof) is not bytes or not 1 <= len(proof) <= 4096
                        or type(response_id) is not str
                        or not re.fullmatch(r"(?:chatcmpl-)?[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",
                                            response_id)):
                    raise tool_rounds.RoundError("invalid completion envelope")
                if response_id in self._completion_ids:
                    raise tool_rounds.RoundConflict("repeated completion ID")
                try:
                    valid = verifier.verify_completion(
                        session_id=self._session_id, request_id=self._request_id,
                        draft_id=self._draft_id, round_number=self._rounds.rounds + 1,
                        response_id=response_id, payload=payload, proof=proof)
                except TimeoutError:
                    raise tool_rounds.RoundTimeout("completion verification timed out") from None
                except Exception:
                    raise tool_rounds.RoundRefused("completion verification unavailable") from None
                self._ready()
                if valid is not True:
                    raise tool_rounds.RoundRefused("unverified completion")
                message = _assistant_message(payload, response_id)
                self._completion_ids.add(response_id)
            except BaseException:
                self.cancel()
                raise
            return self._rounds.step(message)
        finally:
            self._turn.release()

    def step(self, assistant: dict) -> list[dict]:
        """Accept a structured assistant turn. Plain content never becomes code."""
        if not self._turn.acquire(blocking=False):
            raise tool_rounds.RoundConflict("request busy")
        try:
            return self._rounds.step(assistant)
        finally:
            self._turn.release()

    def step_stream(self, adapter: tool_stream.StreamAdapter, *, response_id: str) -> list[dict]:
        """Consume one authenticated tool-call stream, closing on incomplete input.

        The trusted stream adapter must pin response_id to this draft and
        request, enforce read deadlines and observe cancellation itself.
        """
        if not self._turn.acquire(blocking=False):
            raise tool_rounds.RoundConflict("request busy")
        try:
            if self._stop.is_set():
                raise tool_rounds.RoundCancelled("tool request cancelled")
            if self.state != "READY":
                raise tool_rounds.RoundConflict("request closed")
            try:
                # Stop at the first verified delta reusing a prior round's ID.
                # READY implies every earlier round has a verified tool reply.
                previous_ids = tuple(row["tool_call_id"] for row in self._rounds.history
                                     if row["role"] == "tool")
                calls = tool_stream.assemble_tool_calls(
                    _Stream(adapter, self._stop), response_id=response_id,
                    previous_ids=previous_ids,
                )
            except tool_stream.StreamError:
                if self._stop.is_set():
                    raise tool_rounds.RoundCancelled("tool request cancelled") from None
                self.cancel()
                raise
            except BaseException:
                self.cancel()
                raise
            return self._rounds.step({"role": "assistant", "tool_calls": list(calls)})
        finally:
            self._turn.release()
