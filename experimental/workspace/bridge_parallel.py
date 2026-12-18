"""Bounded, in-memory correlation for a single verified assistant tool-call batch.

Only message data enters or leaves this module. No tool dispatcher or trust
decision lives here: checking a tool result is not verification of a final.
"""
from events import need, token
from bridge_sequence import validate_call, validate_result


MAX_BATCH = 64


def indexed_calls(msg, names, prior_ids):
    """Build the SSE call vector, without changing the JSON/history message."""
    need(type(msg) is dict and set(msg) == {'role', 'content', 'tool_calls'})
    need(msg['role'] == 'assistant' and msg['content'] is None)
    calls = msg['tool_calls']
    need(type(calls) is list and 1 <= len(calls) <= MAX_BATCH)
    seen = set(prior_ids)
    indexed = []
    for index, call in enumerate(calls):
        call_id = validate_call(call, names, seen)
        seen.add(call_id)
        # Keep the original argument string, including whitespace and Unicode.
        indexed.append({'id': call_id, 'type': 'function',
                        'function': dict(call['function']), 'index': index})
    return indexed


def ordered_results(calls, tail):
    """Match a complete client result batch to the most recent committed calls.

    Results may arrive in any order. The returned list is in call declaration
    order, never arrival order or lexical ID order. Keep the original transcript
    for history-prefix and exact-byte checks. No partial continuation is issued.
    """
    need(type(calls) is list and 1 <= len(calls) <= MAX_BATCH)
    need(type(tail) is list and len(tail) == len(calls))
    positions = {}
    for index, call in enumerate(calls):
        need(type(call) is dict)
        key = call.get('id')
        need(token(key) and key not in positions)
        positions[key] = index

    result = [None] * len(calls)
    for msg in tail:
        need(type(msg) is dict)
        key = msg.get('tool_call_id')
        need(token(key) and key in positions)
        index = positions[key]
        need(result[index] is None)
        validate_result(msg, calls[index]['id'])
        result[index] = dict(msg)
    # Equal counts plus unique matched IDs already imply a complete bijection.
    need(all(item is not None for item in result))
    return result
