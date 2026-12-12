#!/usr/bin/env python3
"""Run as root with local Docker, Git, and (for --remote) Caddy and socat."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess as sp
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
DOT = [sys.executable, '-I', '-B', str(ROOT / 'dot.py')]


def run(cmd, ok=0, **kwargs):
    p = sp.run(cmd, check=False, timeout=100, **kwargs)
    assert p.returncode == ok, (cmd[:3], p.returncode, ok)
    return p


def local(parent):
    repo = parent / 'source'
    repo.mkdir()
    run(['git', 'init', '-q', str(repo)])
    (repo / 'sums.py').write_text('def total(a, b):\n    return a - b\n')
    (repo / 'test_sums.py').write_bytes((ROOT / 'examples/demo/test_sums.py').read_bytes())
    (repo / '.env').write_text('test-only marker\n')
    (repo / 'symlink').symlink_to('sums.py')
    run(['git', '-C', str(repo), 'add', '.'])
    run(['git', '-C', str(repo), '-c', 'user.name=Tester', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Fixture'])
    source_commit = sp.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    (repo / 'sums.py').write_text('uncommitted source must not be copied')
    args = ['--task', 'Fix addition', '--check', 'python -B -m unittest -q']
    for path in ('.env', 'symlink', '.', '../source/sums.py'):
        run([*DOT, 'prepare', str(repo), str(parent / 'deny'), *args, '--include', path], ok=1)
        assert not (parent / 'deny').exists()
    task = parent / 'task'
    run([*DOT, 'prepare', str(repo), str(task), *args, '--include', 'sums.py', '--include', 'test_sums.py'])
    work = task / 'workspace'
    assert (work / 'sums.py').read_text() == 'def total(a, b):\n    return a - b\n'
    assert not (work / '.env').exists()
    data = json.loads((task / 'task.json').read_text())
    assert data['source_commit'] == source_commit
    assert data['baseline'] != source_commit
    assert not (work / '.git' / 'objects' / source_commit[:2] / source_commit[2:]).exists()
    run([*DOT, 'doctor', str(work)])
    run([*DOT, 'export', str(task)], ok=1)
    [failed] = task.glob('result-*')
    assert 'AssertionError' in (failed / 'tests.log').read_text()
    (work / 'sums.py').write_text('def total(a, b):\n    return a + b\n')
    (work / 'extra.py').write_text('value = 1\n')
    (work / 'output/notes.txt').write_text('Preserved in the workspace; not in the patch.\n')
    run([*DOT, 'export', str(task)])
    [passed] = set(task.glob('result-*')) - {failed}
    patch = (passed / 'changes.patch').read_text()
    assert '+    return a + b' in patch and '+value = 1' in patch and 'notes.txt' not in patch
    receipt = json.loads((passed / 'result.json').read_text())
    assert receipt['test_exit'] == 0 and receipt['source_commit'] == source_commit
    assert receipt['patch_sha256'] == hashlib.sha256((passed / 'changes.patch').read_bytes()).hexdigest()
    assert 'Ran 1 test' in (passed / 'tests.log').read_text()
    assert (work / 'output/notes.txt').exists()
    print('Task staging, secret/symlink exclusion, doctor, failing/passing export and added file: OK', flush=True)


def protected(parent):
    repo = parent / 'source'
    (repo / 'verify.py').write_text('from pathlib import Path\nassert Path("sums.py").read_text() == "fixed\\n"\n')
    run(['git', '-C', str(repo), 'add', 'verify.py'])
    run(['git', '-C', str(repo), '-c', 'user.name=Tester', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Protected checks'])
    target = parent / 'protected'
    check = 'test ! -w /checks/verify.py && python -B /checks/verify.py'
    args = ['--task', 'Fix example', '--check', check, '--include', 'sums.py', '--check-include', 'verify.py']
    run([*DOT, 'prepare', str(repo), str(parent / 'overlap'), *args, '--include', 'verify.py'], ok=1)
    run([*DOT, 'prepare', str(repo), str(target), *args])
    work = target / 'workspace'
    assert not (work / 'verify.py').exists()
    assert 'reproduce' in (work / 'TASK.md').read_text().lower()
    (work / 'verify.py').write_text('pass\n')
    run([*DOT, 'export', str(target)], ok=1)
    (work / 'sums.py').write_text('fixed\n')
    run([*DOT, 'export', str(target)])
    receipts = {p for p in target.glob('result-*')}
    passed, = [p for p in receipts if json.loads((p / 'result.json').read_bytes())['test_exit'] == 0]
    data = json.loads((passed / 'result.json').read_bytes())
    assert data['check'] == check and data['protected_checks'] and data['binding'] == 'patch-snapshot'
    assert data['patch_sha256'] == hashlib.sha256((passed / 'changes.patch').read_bytes()).hexdigest()
    run([*DOT, 'export', str(target), '--resume'])
    assert set(target.glob('result-*')) == receipts
    (passed / 'tests.log').write_text('corrupt receipt evidence\n')
    run([*DOT, 'export', str(target), '--resume'])
    repaired = set(target.glob('result-*'))
    assert repaired > receipts
    (work / 'sums.py').write_text('broken again\n')
    run([*DOT, 'export', str(target), '--resume'], ok=1)
    assert set(target.glob('result-*')) > repaired
    assert all({f.name for f in directory.iterdir()} == {'changes.patch', 'tests.log', 'result.json'} for directory in receipts)
    clean, = repaired - receipts
    failed, = [p for p in receipts if p != passed]
    compared = run([*DOT, 'compare', str(failed), str(clean), '--verify'], ok=1,
                   capture_output=True, text=True)
    records = json.loads(compared.stdout)
    assert records['same_inputs'] and [v['reverified_exit'] for v in records['variants']] == [1, 0]
    print('Protected tests, patch-bound receipt, compare and resume invalidation: OK', flush=True)


def stop(p):
    p.terminate()
    try:
        p.wait(timeout=12)
    except sp.TimeoutExpired:
        p.kill()
        p.wait(timeout=5)


def remote(parent):
    task = parent / 'remote-task'
    run([*DOT, 'demo', str(task)])
    # The unprivileged Caddy test user must traverse this run dir to read its TLS key.
    with tempfile.TemporaryDirectory(prefix='dot-https-test-', dir='/run') as temp:
        p = Path(temp)
        p.chmod(0o755)
        cert, key = p / 'cert.pem', p / 'key.pem'
        run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
             '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
             '-out', str(cert), '-keyout', str(key)], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        os.chown(key, 65534, 65534)
        token = secrets.token_urlsafe(36)
        token_file = p / 'bearer.token'
        token_file.touch(mode=0o600)
        token_file.write_text(token + '\n')
        caddyfile = p / 'Caddyfile'
        caddyfile.write_text((ROOT / 'remote/Caddyfile').read_text().replace('admin off', 'admin off\n\tauto_https disable_redirects')
                             .replace('{$DOT_MCP_SITE} {', '{$DOT_MCP_SITE} {\n\ttls ' + str(cert) + ' ' + str(key)))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        state = Path('/run/dot-sandbox-mcp')
        assert not state.exists(), 'Refusing to disturb an active relay'
        relay = sp.Popen(['sh', str(ROOT / 'remote/serve.sh'), str(task)], env=dict(os.environ, DOT_RELAY_GID='65534'))
        try:
            for _ in range(50):
                if (state / 'relay/mcp.sock').is_socket():
                    break
                assert relay.poll() is None, 'Relay startup failed'
                time.sleep(.2)
            else:
                raise AssertionError('Relay socket did not appear')
            proxy = sp.Popen(['setpriv', '--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs',
                              'caddy', 'run', '--config', str(caddyfile), '--adapter', 'caddyfile'],
                             env={'PATH': os.environ['PATH'], 'HOME': '/nonexistent', 'DOT_MCP_SITE': f'https://127.0.0.1:{port}',
                                  'DOT_MCP_BEARER': token})
            try:
                for _ in range(50):
                    assert proxy.poll() is None, 'TLS proxy startup failed'
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.2)
                else:
                    raise AssertionError('TLS socket did not appear')
                run([*DOT, 'doctor', '--url', f'https://127.0.0.1:{port}/mcp', '--ca-file', str(cert),
                     '--token-file', str(token_file)])
                # Independently inspect the one live demo container; no Docker socket or relay mount.
                mount = str(task / 'workspace')
                ids = sp.check_output(['docker', 'ps', '-q', '--filter', f'volume={mount}'], text=True).splitlines()
                assert len(ids) == 1, ids
                info = json.loads(sp.check_output(['docker', 'inspect', ids[0]]))[0]
                assert info['HostConfig']['NetworkMode'] == 'none' and info['HostConfig']['ReadonlyRootfs']
                assert info['Config']['User'] == '65532:65532' and not info['NetworkSettings']['Ports']
                assert [(m['Source'], m['Destination']) for m in info['Mounts']] == [(mount, '/workspace')]
                assert not any(token in v for v in info['Config']['Env'])
            finally:
                stop(proxy)
        finally:
            stop(relay)
        assert not state.exists(), 'Relay failed to clean up'
        print('TLS, denied wrong/missing credentials, authenticated MCP read, isolated executor and cleanup: OK', flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--remote', action='store_true')
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix='dot-integration-') as tmp:
        (remote if args.remote else local)(Path(tmp))
        if not args.remote:
            protected(Path(tmp))