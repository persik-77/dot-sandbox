"""Local Chat Completions controls. No browser, client or network access here."""
from collections import deque
import hashlib
import hmac
import math
import os
from pathlib import Path
import re
import stat
import time

# Shared lightweight registry: CLI discovery must not import a browser or aiohttp.
MODELS = {f'{name}-6.2-{level}': (f'gpt-6.2-{name}', level)
          for name, levels in [('astra', 'ultra max xhigh high')]
          for level in levels.split()}
EFFORTS = {'gpt-6.2-astra': ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')}
HERMES_EFFORTS = {model: tuple(level for level in levels if (model, level) in MODELS.values())
                  for model, levels in EFFORTS.items()}
CHAT_PATHS = ('/v1/chat/completions', '/hermes/v1/chat/completions')
# Capacity of the serialized composer string, not a model token window.
BROWSER_LIMIT_UTF16 = 45000
TITLE_TASK = 'title_generation'
# Separate from AUTO (the legacy binding sentinel). Only a model selection
# opts into routing. Never add a pseudo-effort to the manual profile matrix.
AUTO_MODEL = 'dot-auto'
AUTO_LABEL = 'Auto (6.2 Sol)'


LIMIT = 30
WINDOW = 60
PENDING = 'rotate071.pending'
AUTO = 'dot-auto'
CLIENT = re.compile(r'(hermes|opencode|openclaw|cline|continue)-[0-9a-f]{24}')
CHALLENGE = re.compile(r'DOT07[12]-[a-f0-9]{24}')


class Window:
    def __init__(self):
        self.arrivals = deque()

    def admit(self):
        now = time.monotonic()
        while self.arrivals and self.arrivals[0] <= now - WINDOW:
            self.arrivals.popleft()
        if len(self.arrivals) >= LIMIT:
            return max(1, math.ceil(self.arrivals[0] + WINDOW - now))
        self.arrivals.append(now)
        return 0


def binding(headers):
    """The profile ID is a namespace, NEVER an implicit conversation ID."""
    client = headers.get('X-Dot-Client')
    value = headers.get('X-Dot-Binding')
    conversation = headers.get('X-Dot-Conversation')
    if client is not None and not CLIENT.fullmatch(client):
        raise ValueError('invalid client namespace')
    if value == AUTO:
        value = conversation
    elif conversation is not None:
        raise ValueError('ambiguous binding')
    if value is not None and (not value.strip() or value.strip() != value or not value.isprintable()
            or value.casefold() in (AUTO, 'undefined', 'null') or '${' in value or '{env:' in value
            or 'DOT_CHAT_BINDING' in value or len(value) > 512):
        raise ValueError('invalid binding; use a unique conversation ID')
    return value


def owner(key, headers, user):
    from core070_state import scoped
    fields = ('scope', binding(headers), headers.get('X-Dot-User', user))
    client = headers.get('X-Dot-Client')
    return scoped(key, *fields, client) if client else scoped(key, *fields)


class Receipts:
    """One-use evidence of a completed challenge, not of client identity."""
    def __init__(self):
        self.seen = deque(maxlen=64)

    def record(self, client, question, answer, model='astra-6.2-ultra'):
        if (client and model in MODELS and isinstance(answer, str) and CHALLENGE.fullmatch(answer.strip())
                and isinstance(question, str) and answer.strip() in question):
            self.seen.append((client, answer.strip(), model, time.monotonic()))

    def consume(self, client, code, model='astra-6.2-ultra'):
        for entry in self.seen:
            if entry[:3] == (client, code, model):
                self.seen.remove(entry)
                return time.monotonic() - entry[3] <= 300
        return False


def private_key(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        if os.name == 'nt':
            import sys
            from pathlib import Path as _Path
            sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
            from windows.win_os import private_ok
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 512
                    or not private_ok(_Path(path).parent) or not private_ok(_Path(path))
                    or not os.path.samestat(info,_Path(path).lstat())):
                raise ValueError('private key required')
        elif (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 512):
            raise ValueError('private key required')
        value = f.read(513).decode('ascii').strip()
    if not re.fullmatch(r'[!-~]{32,512}', value):
        raise ValueError('invalid key')
    return value


def proof(value):
    return hashlib.sha256(value.encode()).hexdigest()


def activate(root, current, expected):
    # Possession of a bearer token alone cannot trigger a rotation. The CLI
    # must have staged this exact private file under the same DOT_HOME.
    root = Path(root)
    pending = root / PENDING
    fresh = private_key(pending)
    if (fresh == current or not re.fullmatch('[a-f0-9]{64}', fresh) or
            not hmac.compare_digest(private_key(root / 'key'), current) or
            not hmac.compare_digest(proof(fresh).encode(), expected.encode())):
        raise ValueError('rotation not staged')
    os.replace(pending, root / 'key')
    return fresh


def public_health(report, perf, models):
    """Do not propagate arbitrary strings, nested fields or plugin diagnostics."""
    def number(x):
        return x if type(x) in (float, int) and 0 <= x < 10**12 else None
    result = {}
    for field in ('ready', 'browser', 'authorized', 'warm', 'busy', 'pending_verification',
                  'tools', 'vision', 'image_transport'):
        value = report.get(field)
        if field in report:
            result[field] = value if type(value) is bool else perf.UNKNOWN
    for field, choices in [('transport', ('Accessible', 'Browser', 'Desktop')),
                           ('streaming', ('incremental', 'single_prefix', 'final_only')),
                           ('last_error', perf.ERRORS + (None,))]:
        value = report.get(field)
        result[field] = value if value in choices else perf.UNKNOWN
    for field in ('requests_in_flight', 'samples', 'average_latency_ms'):
        result[field] = number(report.get(field))
    timings = report.get('last_ms')
    result['last_ms'] = {k: number(timings[k]) for k in perf.STAGES if k in timings} if isinstance(timings, dict) else {}
    profiles = report.get('profiles')
    result['profiles'] = [m for m in models if isinstance(profiles, list) and m in profiles]
    result['confirmed_profiles'] = perf.UNKNOWN
    return result
