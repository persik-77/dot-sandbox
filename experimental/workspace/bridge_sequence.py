"""Pure correlation rules for RC3 tool turns. No dispatch, storage, or authority.

Call IDs are opaque and local to one binding's committed history. Tool content
is caller-supplied data, never a trusted assistant answer or a receipt.
"""
from events import need, parse, token


def validate_call(call, names, seen):
    """Return one new ID; do not mutate the caller's set or call dictionary."""
    need(type(call) is dict and set(call) == {'id', 'type', 'function'})
    cid = call['id']
    need(call['type'] == 'function' and token(cid) and cid not in seen)
    fn = call['function']
    need(type(fn) is dict and set(fn) == {'name', 'arguments'})
    need(token(fn['name']) and fn['name'] in names)
    need(type(fn['arguments']) is str)
    # Use the same JSON parser, object/size checks and duplicate-key rule as RC3.
    # Do not canonicalize the arguments string in the wire response.
    parse(fn['arguments'].encode('utf-8'))
    return cid


def validate_result(msg, expected_id):
    """Associate one explicit client result with its still-outstanding ID."""
    need(type(msg) is dict and set(msg) == {'role', 'tool_call_id', 'content'})
    need(token(expected_id) and msg['role'] == 'tool')
    need(type(msg['tool_call_id']) is str and msg['tool_call_id'] == expected_id)
    need(type(msg['content']) is str)  # includes the valid empty result


def seen_call_ids(messages):
    """Return issued IDs; reject reuse, orphan results or crossing a round.

    Input is the bridge's bound transcript, not authority to replace history.
    A final open group is allowed (the next input may complete it). This walk
    accepts either ordering of a parallel group's results. The continuation
    validator independently enforces the per-request complete-tail rule.
    Old tool names need not be in the *current* turn's catalog.
    """
    need(isinstance(messages, list))
    seen = set()
    pending = set()
    for msg in messages:
        need(type(msg) is dict)
        role = msg.get('role')
        if role == 'tool':
            cid = msg.get('tool_call_id')
            need(token(cid) and cid in pending)
            validate_result(msg, cid)
            pending.remove(cid)
            continue
        need(not pending)
        if 'tool_calls' not in msg:
            continue
        calls = msg['tool_calls']
        need(role == 'assistant' and type(calls) is list and calls)
        for call in calls:
            need(type(call) is dict)
            cid = call.get('id')
            need(token(cid) and cid not in seen)
            seen.add(cid)
            pending.add(cid)
    return seen
