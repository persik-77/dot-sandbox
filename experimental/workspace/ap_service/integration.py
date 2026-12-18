"""Join trusted, detached observations. Never import a plugin named by input."""
from hashlib import sha256
import json

import ap_accept
import ap_core
import ap_routes
from dot_fleet import FleetRouter
from .adapters import PackageAdapters
from .contract import canonical_json, hold, snapshot_shape
from .engine import evaluate_tick
from .scheduler import gate

_SCOPE = ('version', 'project_id', 'task_id', 'attempt', 'revision')
_EXTRA = {'mode', 'schedule', 'route_view', 'accept_view'}


def candidate_pin(s):
    """Identity for acceptance of the assembled per-requirement output set."""
    return sha256(canonical_json(['ap060.outputs.v1', s['policy']['scope'],
                                  s['artifacts']]).encode('ascii')).hexdigest()


def _view(s, key):
    view = s['policy'][key]
    if (not snapshot_shape(view) or any(view[k] != s[k] for k in _SCOPE)
            or view['now_utc'] > s['now_utc']
            or not set(view['allowed_slots']) <= set(s['allowed_slots'])):
        raise ValueError('foreign projection')
    return dict(view, now_utc=s['now_utc'])


def _core(s):
    return ap_core.decide(dict(s, policy={k:v for k,v in s['policy'].items() if k not in _EXTRA}))


def _accept(s):
    intent = _core(s)
    if intent['action'] == 'CHECK':
        # A local test or an unverified report is not project closure.
        return intent
    a = _view(s, 'accept_view')
    criteria = {row['id']:row for row in a['requirements']}
    if (intent['action'] != 'DONE' or a['policy']['acceptance']['candidate_sha256'] != candidate_pin(s)
            or not all(row['id'] in criteria for row in s['requirements'])
            or any(edge['requires'] not in criteria[edge['id']].get('depends_on', [])
                   for edge in s['dependencies']) or a['policy']['acceptance'].get('handoff') is not None):
        return hold(s, 'acceptance_scope_mismatch')
    result = ap_accept.evaluate(a)
    result['payload']['stages'] = intent['payload']['stages']
    return result


def _fix(s, intent):
    # Only a core-classified failure with the complete original history may
    # propose repair. Acceptance-only triage is never a grant to retry.
    p = intent['payload']
    return (intent == _core(s) and p['retry'] is False and p['fixes_used'] < p['max_fixes'] <= 3
            and bool(p['approach']) and p['external_action_allowed'] is False)


def _route(s, fleet):
    intent = _core(s)
    action, p = intent['action'], intent['payload']
    r = _view(s, 'route_view')
    job = r['policy']['route']
    if (action not in ('ASSIGN', 'RESUME', 'HANDOFF') or job['kind'] != 'module'
            or job['requirement_id'] != p['requirement_id'] or job['target'] != 'dot'
            or r['policy']['unresolved_effect'] is not False):
        return hold(s, 'route_scope_mismatch')
    if action == 'HANDOFF':
        veto = gate(s, action='RESUME')
        if veto is not None:
            return veto
    result = fleet.assign(r)
    if result['action'] not in ('ASSIGN', 'HANDOFF'):
        return result
    route = result['payload']
    if action == 'RESUME' and result['action'] == 'ASSIGN':
        # READY is capacity proof only. Keep the sealed same-slot continuation.
        result['action'] = 'RESUME'
        result['reason'] = intent['reason']
    if action == 'HANDOFF':
        cp, packet = p['checkpoint'], route['checkpoint']
        if (packet['source_slot'] != cp['source_slot'] or packet['saved_at'] != cp['saved_utc']
                or packet['next_step'] != cp['requirement_id']
                or packet['deadline_utc'] != cp['deadline_utc']
                or any(packet[k] != canonical_json(cp[k]) for k in ('diff','next_action'))
                or any(packet[k] != list(map(canonical_json,cp[k])) for k in ('results','failures'))):
            return hold(s, 'handoff_projection_mismatch')
    route['progress'] = p
    return result


def _proof(s, intent, routed):
    p, r = intent['payload'], routed['payload']
    slot = r['slot']
    return (p == r['progress'] and p['requirement_id'] == r['requirement_id']
            and slot in s['allowed_slots'] and slot == p.get('slot',slot)
            and any(w['slot'] == slot and w['available'] is True for w in s['workers'])
            and r['lease']['slot_id'] == slot and r['lease']['launch_allowed'] is False
            and r['external_action_allowed'] is False and r['launch_allowed'] is False
            and r['valid_before_ms'] > s['now_utc'] * 1000)


# Only this exact host binding opts into projection translation in Dot MCP.
BOUND = PackageAdapters(decide=_core, assign=ap_routes.assign, evaluate=_accept,
                        route_proof=_proof, fix_proof=_fix)


def plan(snapshot, *, fleet=None):
    if fleet is None:
        fleet = FleetRouter()
    if type(fleet) is not FleetRouter:
        return hold(snapshot, 'invalid_fleet')
    from dataclasses import replace
    ports = replace(BOUND, assign=lambda s: _route(s, fleet))
    return evaluate_tick(snapshot, packages=ports)


def enqueue(writer, cut):
    """Trusted service API. Preserve signed logical revision across SQLite CAS."""
    if not snapshot_shape(cut) or 'scope' not in cut['policy']:
        raise ValueError('expected scoped core observation')
    row = {k:cut[k] for k in (*_SCOPE,'now_utc','allowed_slots')}
    row.update(status='AP060_QUEUE', revision=0, policy={'cut':cut}, requirements=[],
               dependencies=[], evidence=[], workers=[], history=[], artifacts=[], limits={}, checkpoint={})
    return writer.admit(row)


def observe(row, *, fleet=None):
    try:
        row = json.loads(canonical_json(row))
        cut = row['policy']['cut']
        if (set(row['policy']) != {'cut'} or not snapshot_shape(cut)
                or any(row[k] != cut[k] for k in (*_SCOPE[:-1], 'allowed_slots'))
                or cut['now_utc'] > row['now_utc'] or 'scope' not in cut['policy']
                or any(row[k] for k in ('requirements','dependencies','evidence','workers',
                                       'history','artifacts','limits','checkpoint'))):
            raise ValueError
        out = plan(dict(cut, now_utc=row['now_utc']), fleet=fleet)
        out['payload']['logical_revision'] = cut['revision']
        out['revision'] = row['revision']
        return out
    except (ValueError, KeyError, TypeError):
        return hold(row, 'invalid_queued_cut')


def record_checks(writer, event, pairs, *, now_utc):
    """Trusted writer only, never raw RPC/CLI. Append receipts for queued checks.

    The producer authenticates the checker. Bind each pair to a previously
    requested check and re-evaluate the exact cut before the SQLite CAS.
    """
    from .journal import JournalError
    from .service import _event_id
    latest = writer.latest_event(event['project_id'], event['task_id'])
    if latest is None or canonical_json(latest, limit=3<<20) != canonical_json(event, limit=3<<20):
        raise JournalError('STALE_REVISION')
    verdict = latest['decision']
    old = dict(latest['snapshot'], revision=latest['revision'], now_utc=now_utc)
    if (old['status'] != 'AP060_QUEUE' or verdict['action'] != 'CHECK'
            or not verdict['payload'].get('checks') or not pairs):
        raise ValueError('no pending acceptance checks')
    new = json.loads(canonical_json(old))
    view = new['policy']['cut']['policy']['accept_view']
    requests = {c['request_id']:c for c in verdict['payload']['checks']}
    fields = ('project_id','task_id','attempt','candidate_sha256','request_id',
              'request_revision','criterion_id','checker_id','check_kind')
    for history, proof in pairs:
        check = requests.pop(history.get('request_id'), None)
        if (not check or history.get('kind') != 'accept_check' or history.get('state') != 'RECORDED'
                or proof.get('kind') != 'accept_check_result'
                or any(type(row.get(k)) is not type(check[k]) or row[k] != check[k]
                       for row in (history,proof) for k in fields)):
            raise ValueError('unbound check result')
        view['history'].append(history)
        view['evidence'].append(proof)
    new = json.loads(canonical_json(new))
    result = observe(new)
    return writer._append(new, result, event_id=_event_id(new,result), expected=old)
