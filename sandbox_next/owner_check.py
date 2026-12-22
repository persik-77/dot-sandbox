"""Local owner diff review only. Parse a proposal without importing or running it."""
import difflib
import io
from hashlib import sha256
import subprocess
import sys
import policy


_CHECK = """
import resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (2,2))
resource.setrlimit(resource.RLIMIT_AS, (192 << 20,192 << 20))
resource.setrlimit(resource.RLIMIT_CORE, (0,0))
import io, tokenize
raw = sys.stdin.buffer.read()
if tokenize.detect_encoding(io.BytesIO(raw).readline)[0] not in ('utf-8', 'utf-8-sig'):
    raise ValueError
compile(raw, '<proposal>', 'exec', dont_inherit=True)
"""


def review(book, project, actor, task, path, *, proposal=None):
    if not path.endswith('.py'):
        raise ValueError
    grant, before = book.review_source(project, actor, task, path)
    after = sys.stdin.buffer.read(65537) if proposal is None else proposal
    if len(after) > 65536 or before == after:
        raise ValueError
    policy.scan_file(path, after)
    for data in (before, after):
        if (data and not data.endswith(b'\n')) or b'\r' in data or data.count(b'\n') > 2000:
            raise ValueError
    subprocess.run([sys.executable, '-IBS', '-c', _CHECK], input=after, timeout=4,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, env={}, cwd='/')
    patch = ''.join(difflib.unified_diff(io.StringIO(before.decode()).readlines(), io.StringIO(after.decode()).readlines(),
                                         'a/'+path, 'b/'+path))
    policy.patch_scan(patch.encode())
    if not patch or book.review_source(project, actor, task, path) != (grant, before):
        raise ValueError
    return dict(execution_authorized=False, syntax_checked=True, tests_run=False, patch=patch,
                source_sha=grant['revision'], before_sha=sha256(before).hexdigest(),
                after_sha=sha256(after).hexdigest(), patch_sha=sha256(patch.encode()).hexdigest())
