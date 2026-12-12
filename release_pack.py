"""Build unsigned v0.4.0 updater assets from Git objects, never the worktree."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = '0.4.0'
ARCHES = ('amd64', 'arm64')
LIMIT = 64 * 1024 * 1024
# Exact paths only: even tracked local state, credentials and build outputs stay out.
FILES = frozenset('''
.dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
install.sh dot dot-sandbox run.sh remote/connect.py
build_env.py checkpoints.py cli040.py compare.py connect_guide.py core.py dashboard.py
dot.py environments.py handoff.py init_wizard.py integrations.py intelligence.py
lifecycle.py policy.py projects.py results.py review.py sessions.py setup_cli.py
smoke.py storage.py updater.py verify.py wire_meter.py
profiles/manifest.json profiles/package.json examples/profile-smoke.py
examples/demo/sums.py examples/demo/test_sums.py examples/demo/README.md
examples/fullstack/api.py examples/fullstack/test_api.py examples/fullstack/package.json
examples/fullstack/index.html examples/fullstack/src/main.jsx
examples/react/package.json examples/react/index.html examples/react/src/main.jsx
'''.split())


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
            raise ValueError('Unexpected release entry: ' + name)
        entries[name] = (mode, oid)
    if FILES - entries.keys():
        raise ValueError('Missing release files: ' + ', '.join(sorted(FILES - entries.keys())))
    # Stored entries, fixed ZIP epoch and Unix attributes avoid zlib, TZ and umask drift.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as package:
        for name, (mode, oid) in sorted(entries.items()):
            data = git('cat-file', 'blob', oid)
            if name.endswith('.py'):
                compile(data, name, 'exec')
            if name == 'dot.py' and f'Dot Sandbox {VERSION}'.encode() not in data:
                raise ValueError('Unexpected CLI version')
            info = zipfile.ZipInfo(name)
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
