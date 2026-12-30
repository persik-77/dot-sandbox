"""Build unsigned v0.14.1 Core updater assets from Git objects, never the worktree."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = '0.14.1'
ARCHES = ('amd64', 'arm64')
LIMIT = 64 * 1024 * 1024
# Exact paths only: even tracked local state, credentials and build outputs stay out.
FILES = frozenset('''
.dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
install.sh dot dot-sandbox run.sh remote/connect.py
build_env.py checkpoints.py cli.py compare.py connect_guide.py core.py dashboard.py
dot.py environments.py handoff.py init_wizard.py integrations.py intelligence.py
lifecycle.py policy.py projects.py results.py review.py sessions.py setup_cli.py
smoke.py storage.py updater.py verify.py wire_meter.py
profiles/manifest.json profiles/package.json examples/profile-smoke.py
examples/demo/sums.py examples/demo/test_sums.py examples/demo/README.md
examples/fullstack/api.py examples/fullstack/test_api.py examples/fullstack/package.json
examples/fullstack/index.html examples/fullstack/src/main.jsx
examples/react/package.json examples/react/index.html examples/react/src/main.jsx
'''.split())

# Standalone under python -IB: do not import policy from the worktree or run
# code from the commit. This is a preflight, not a substitute for human review.
# A numeric version suffix such as package@1.2.3 is not a mail domain.
_MAIL = re.compile(r'(?<![\w.+%-])[\w.+%-]+@(?:[\w-]+\.)+[^\W\d_][\w-]*')
_FIXTURES = {'sandbox@example.invalid', 'fixture@example.invalid'}
_PRIVATE = re.compile(
    r'(?:/home/|/Users/|[A-Z]:[\\/]+Users[\\/]+)[\w.-]+'
    r'|(?<!\w)\+[1-9](?:[ -]?[0-9]){8,14}(?![0-9])'
    r'|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----'
    r'|\b(?:gh[pousr]_[\w-]{30,}|github_pat_[\w-]{35,}|xox[bpors]-[\w-]{18,}'
    r'|AKIA[A-Z0-9]{16}|sk-[\w-]{24,}|Bearer[ \t]+[\w.+/=-]{16,})'
    r'|://[^/\s:@]+:[^/\s@]+@'
    # Shell/Docker assignments can be bare; quoted literals can contain
    # punctuation. Do not treat $VAR references or Python calls as literals.
    r"""|(?:api[_-]?key|token|password|secret)['"]?\s*[:=]\s*"""
    r"""(?:['"](?!\$)[^'"\r\n]{12,}['"]|[\w+/@.=!%:-]{12,}(?=$|[\s,;#}]))""",
    re.IGNORECASE,
)


def _preflight(name, data):
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('Expected UTF-8 release source: ' + name) from None
    if ('\0' in text or _PRIVATE.search(text)
            or any(m.group() not in _FIXTURES for m in _MAIL.finditer(text))):
        raise ValueError('Inspect release content privately: ' + name)
    if name.endswith('.py'):
        try:
            compile(data, name, 'exec')
        except (SyntaxError, ValueError):
            raise ValueError('Invalid release source: ' + name) from None


def git(*args):
    return subprocess.check_output(['git', '--no-replace-objects', *args], cwd=ROOT)


def archive(revision):
    if not re.fullmatch('[0-9a-f]{40}', revision) or git('cat-file', '-t', revision) != b'commit\n':
        raise ValueError('Expected a full Git commit SHA')
    entries = {}
    for record in git('ls-tree', '-rz', revision, '--', *sorted(FILES)).split(b'\0'):
        if not record:
            continue
        header, raw = record.split(b'\t', 1)
        mode, kind, oid = header.decode('ascii').split()
        name = raw.decode('utf-8')
        if (name not in FILES or name in entries or kind != 'blob'
                or mode not in ('100644', '100755')):
            raise ValueError('Unexpected release entry')
        entries[name] = (mode, oid)
    if FILES - entries.keys():
        raise ValueError('Missing release files: ' + ', '.join(sorted(FILES - entries.keys())))
    # Stored entries, fixed ZIP epoch and Unix attributes avoid zlib, TZ and umask drift.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as package:
        for name, (mode, oid) in sorted(entries.items()):
            data = git('cat-file', 'blob', oid)
            _preflight(name, data)
            if name == 'dot.py' and f"version='Dot Sandbox {VERSION}'".encode() not in data:
                raise ValueError('Unexpected CLI version')
            # Existing Core updaters enforce an exact archive allowlist.
            info = zipfile.ZipInfo('cli040.py' if name == 'cli.py' else name)
            info.create_system = 3
            info.external_attr = int(mode, 8) << 16
            package.writestr(info, data)
            if buffer.tell() > LIMIT:
                raise ValueError('Updater size limit exceeded')
    if buffer.tell() > LIMIT:
        raise ValueError('Updater size limit exceeded')
    return buffer.getvalue()


def build(revision, output):
    data = archive(revision)
    digest = hashlib.sha256(data).hexdigest()
    manifest = dict(version=VERSION, settings_schema=1, revision=revision,
                    sha256={arch: digest for arch in ARCHES})
    output.mkdir(mode=0o700)  # Never mix with a stale signature or overwrite a release.
    for arch in ARCHES:
        (output / f'dot-sandbox-linux-{arch}.zip').write_bytes(data)
    (output / 'manifest.json').write_bytes((json.dumps(manifest, sort_keys=True) + '\n').encode())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision', help='full commit SHA')
    parser.add_argument('output', type=Path, help='new output directory')
    args = parser.parse_args()
    build(args.revision, args.output)
