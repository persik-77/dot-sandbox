"""Single-attempt client for one already inherited, private stdio capability.

The trusted host supplies one exclusive session with authenticated_peer() and
exchange(request); these are local adapter methods, not MCP wire methods.
Peer identity must come from the trusted owner/launcher, not from initialization
metadata, the reply, or the payload. The host must bind the same immutable
endpoint to that identity throughout the exchange. No endpoint discovery,
dialing, process launch, fallback or transport selection is performed here.
"""

from threading import Lock, RLock
from weakref import ref


class RelayPeerError(RuntimeError):
    """No trusted match for the expected peer; no exchange was attempted."""


class RelayStateError(RuntimeError):
    """This single-use client cannot make another attempt."""


class RelayInterrupted(RuntimeError):
    """No usable bound reply; the operation's outcome may be unknown."""


def _identifier(value):
    # Opaque, case-sensitive identifiers. Never normalize or coerce.
    return type(value) is str and bool(value)


# Object-identity tombstones, not a map of recipients or a pool of sessions.
# Keep the claim while the same adapter object exists, including after send or
# client deletion. Never compare adapters by application-defined equality.
# A different wrapper or process can alias the same pipe: only its trusted
# launcher can exclude that, and must do so before issuing this capability.
_claim_lock = RLock()
_claims = {}


def _claim_session(session):
    key = id(session)

    def discard(expired):
        with _claim_lock:
            if _claims.get(key) is expired:
                del _claims[key]

    try:
        witness = ref(session, discard)
    except TypeError:
        raise RelayStateError("session identity cannot be tracked") from None
    with _claim_lock:
        prior = _claims.get(key)
        if prior is not None and prior() is session:
            raise RelayStateError("private session already claimed")
        _claims[key] = witness



class RelayClient:
    """Bind the owner-approved peer, recipient and task, never caller payload fields.

    Use one instance per exclusive inherited session. Host owns lifecycle,
    deadlines, non-retryable I/O and persistent single-use task claims; never
    reconstruct a client for an uncertain task. Results are untrusted data.
    """

    __slots__ = ("_lock", "_slot")

    def __init__(self, *, session, expected_peer, recipient, task_id):
        if hasattr(self, "_lock"):
            raise RelayStateError("private relay client cannot be rebound")
        if not _identifier(expected_peer):
            raise RelayPeerError("expected authenticated peer is required")
        if not _identifier(recipient) or not _identifier(task_id):
            raise ValueError("recipient and task_id must be nonempty strings")
        _claim_session(session)
        self._lock = Lock()
        self._slot = (session, expected_peer, recipient, task_id)

    def __getstate__(self):
        # Even a shallow copy would duplicate the single-use capability.
        raise TypeError("private relay clients cannot be copied or serialized")

    def send(self, payload):
        # Claim before any adapter callback. A concurrent or reentrant caller
        # fails immediately, even while the first caller is blocked on I/O.
        with self._lock:
            if self._slot is None:
                raise RelayStateError("private relay attempt already consumed")
            session, expected_peer, recipient, task_id = self._slot
            self._slot = None

        try:
            peer = session.authenticated_peer()
        except Exception:
            raise RelayPeerError("local peer attestation unavailable") from None
        if not _identifier(peer) or peer != expected_peer:
            raise RelayPeerError("local peer attestation does not match")

        # The adapter's transport must never reconnect, switch peers, or retry.
        # Neither an exception nor a malformed response proves non-delivery.
        try:
            reply = session.exchange({
                "recipient": recipient, "task_id": task_id, "payload": payload,
            })
        except Exception:
            raise RelayInterrupted("private relay exchange interrupted") from None

        if type(reply) is not dict:
            raise RelayInterrupted("private relay returned an invalid response")
        # A plain decoded response belongs exclusively to this exchange.
        returned_recipient = reply.get("recipient")
        returned_task = reply.get("task_id")
        if (not _identifier(returned_recipient) or returned_recipient != recipient
                or not _identifier(returned_task) or returned_task != task_id
                or "result" not in reply or "error" in reply):
            raise RelayInterrupted("private relay returned no bound result")
        return reply["result"]
