"""Read-only recovery of one already-issued, synthetic or host-admitted turn.

The *only* mutable operations here commit a matched proposal locally. No issue,
tool execution, automatic retry, timeout reset, or caller-supplied final exists.
"""
import hashlib
import time

from events import need, pack, parse, token


def _pending(db, events, principal, sid, binding, req):
    sub = events.active(db, principal, sid)
    ctx = db.execute(
        'SELECT history FROM context WHERE binding=? AND sid=? AND principal=? AND pending=?',
        (binding, sid, principal, req),
    ).fetchone()
    t = db.execute('SELECT * FROM turns WHERE req=? AND sid=?', (req, sid)).fetchone()
    need(ctx is not None and t is not None and t['state'] == 'RECEIVED')
    fields = parse(t['fields'])
    need(fields == dict(queue=sub['q'], request=req, binding=binding,
                        digest=hashlib.sha256(t['body']).hexdigest()))
    need(token(t['event']))
    return ctx, t, fields


def reconcile_pending(provider, req, render):
    """Retry *observation* of RECEIVED only; propagate failures with intent intact."""
    from bridge import ROUTE

    p, sid, binding = provider.p, provider.sid, provider.binding
    events, host = provider.events, provider.host
    need(host is not None and token(req) and token(binding))

    def admit():
        # No database transaction around host reads. Revocation of the local
        # subscription and pending ownership are rechecked transactionally.
        need(provider.host is host and (p, sid, binding) ==
             (provider.p, provider.sid, provider.binding))
        need(host.admitted(dict(principal=p, subscription=sid, binding=binding,
                                route=dict(ROUTE))) is True)

    admit()
    with events.tx() as db:
        ctx, turn, fields = _pending(db, events, p, sid, binding, req)
        pin = (ctx['history'], turn['event'], turn['fields'], turn['body'])
        key = dict(fields, principal=p, subscription=sid, eventId=turn['event'],
                   route=dict(ROUTE), attempt=1)

    rid, exact = host.read_final(key)
    need(token(rid) and type(exact) is bytes)
    admit()
    with events.tx() as db:
        ctx, turn, _ = _pending(db, events, p, sid, binding, req)
        need(pin == (ctx['history'], turn['event'], turn['fields'], turn['body']))
        # A local return_turn is only a proposal. Demand independent matching
        # bytes and ID even for tool-call proposals and after reopening storage.
        need(rid == turn['rid'] and exact == turn['answer'])
        body, msg = parse(turn['body']), parse(exact)
        need(msg.get('role') == 'assistant')
        wire = render(body, msg, req, int(time.time()))
        history = pack(dict(messages=body['messages'] + [msg]))
        need(db.execute(
            'UPDATE context SET history=?,pending=NULL WHERE binding=? AND sid=? AND principal=? AND pending=?',
            (history, binding, sid, p, req),
        ).rowcount == 1)
        need(db.execute(
            "UPDATE turns SET state='COMMITTED' WHERE req=? AND sid=? AND state='RECEIVED'",
            (req, sid),
        ).rowcount == 1)
    return wire
