"""Local policy and fresh, host-owned helper telemetry. Never trust a client or DOM echo."""
import hashlib
import secrets
import time

BASE = 'gpt-6.2-astra'
DEFAULT = 'astra-6.2-ultra'
LEVELS = ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')
# Syntax candidates, NOT a discovery result. Never equate a distinct model
# identifier with an effort named persistent. Each wire pair needs its own proof.
POLICY = {BASE: LEVELS, 'gpt-6.3-astra': LEVELS + ('persistent',),
          'gpt-6.3-astra-persistent': LEVELS}
COMPAT = {BASE: LEVELS}
PRESET_ENV = 'DOT_PROVIDER_PRESET'


def select_preset(catalog, requested=DEFAULT):
    """An exact setup choice, never the first available alternative."""
    if not isinstance(requested, str) or requested not in catalog or requested not in presets(POLICY):
        raise ValueError(f'Preset unavailable. Check provider models and explicitly set {PRESET_ENV}.')
    return requested


def auto_available(pairs):
    # Auto is the existing compatibility policy, not permission to move
    # between families when one of the router's choices is unavailable.
    return pairs.get(BASE) == LEVELS


def presets(efforts):
    result = {}
    for model, levels in POLICY.items():
        _, version, family = model.split('-', 2)
        for level in reversed(levels):
            if level not in ('low', 'medium') and level in efforts.get(model, ()):
                result[f'{family}-{version}-{level}'] = (model, level)
    return result


def thinking(efforts):
    return {m: tuple(v for v in levels if v not in ('low', 'medium'))
            for m, levels in efforts.items() if any(v not in ('low', 'medium') for v in levels)}


def sanitized(data):
    """Only copy locally known pairs from a validated, owned listener."""
    if not isinstance(data, dict):
        return {}
    return {m: tuple(v for v in levels if v in data[m]) for m, levels in POLICY.items()
            if isinstance(data.get(m), (list, tuple)) and any(v in data[m] for v in levels)}


class Capabilities:
    """No positive cache. Optional synchronous local reader, never installed via HTTP.

    A reader must authenticate independent runtime events, not generate a receipt
    from the request. Discovery and execution are separate trust decisions.
    """
    def __init__(self, source=None):
        self.source = source
        self.denied = {}

    def discover(self, remote, helper=None):
        mode = 'resume' if helper is not None else 'new'
        version = 'compat'
        pairs = COMPAT
        status = 'UNVERIFIED'
        if self.source is not None:
            challenge = secrets.token_hex(16)
            try:
                record = self.source.discover(remote=remote, mode=mode, helper=helper, challenge=challenge)
            except Exception:
                return {}, 'TEMPORARY', None
            if not (type(record) is dict and record.get('source') == 'helper-runtime'
                    and record.get('remote') == remote and record.get('challenge') == challenge
                    and record.get('mode') == mode and 'helper' in record and record['helper'] == helper
                    and type(record.get('generation')) is str and 0 < len(record['generation']) <= 128
                    and type(record.get('at')) in (int, float) and time.time()-60 <= record['at'] <= time.time()
                    and type(record.get('pairs')) is dict):
                return {}, 'UNVERIFIED', None
            version = record['generation']
            pairs = sanitized(record['pairs'])
            status = 'DISCOVERED'
        epoch = (remote, version, mode, helper)
        now = time.monotonic()
        self.denied = {k: end for k, end in self.denied.items() if end > now}
        allowed = {m: tuple(v for v in levels if (epoch,m,v) not in self.denied)
                   for m,levels in pairs.items()}
        return {m: levels for m,levels in allowed.items() if levels}, status, epoch

    def refuse(self, epoch, model, effort):
        self.denied[epoch,model,effort] = time.monotonic() + 300

    def attest(self, epoch, owner, job, turn, child, text, pair):
        remote, version, mode, previous = epoch
        try:
            record = self.source.receipt(owner=owner, remote=remote, job=job, turn=turn)
        except Exception:
            return 'TEMPORARY'
        expected = dict(source='helper-runtime', generation=version, owner=owner, remote=remote,
                        job=job, turn=turn, child=child, mode=mode, previous=previous, terminal=True,
                        sha256=hashlib.sha256(text.encode()).hexdigest())
        if type(record) is not dict or not all(k in record and type(record[k]) is type(v)
                                              and record[k] == v for k,v in expected.items()):
            return 'UNVERIFIED'
        observations = [(record.get(stage+'_model'),record.get(stage+'_effort'))
                        for stage in ('accepted','confirmed')]
        if any(type(field) is not str or not field or field.casefold() in ('unknown','unverified')
               for observation in observations for field in observation):
            return 'UNVERIFIED'
        if any(observation != pair for observation in observations):
            return 'MISMATCH'
        return 'CONFIRMED'
