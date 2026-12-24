"""Full check against a real WSL2 or Lima VM. Creates the VM, so run it on a disposable machine:

    python -B tests/vm_e2e.py --create-vm
"""
import io
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'provider061')]
from vmhost import VMError, cli, guest, tasks, workers

CLI = [sys.executable, '-B', str(ROOT / 'vmhost/cli.py')]


def vm(*args, data=b'', code=0):
    print('+ vm', *args, flush=True)
    result = sp.run([*CLI, *map(str, args)], input=data, capture_output=True)
    text = (result.stdout + result.stderr).decode('utf-8', 'replace')
    print(text, flush=True)
    if code is not None and result.returncode != code:
        raise SystemExit(f'vm {args[0]} returned {result.returncode}, expected {code}')
    return result.returncode, result.stdout


def need(value, what):
    if not value:
        raise SystemExit('FAILED: ' + what)
    print('ok:', what, flush=True)


def git(repo, *args):
    return sp.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=fixture@example.invalid',
                   '-c', 'core.autocrlf=false', *args], check=True, capture_output=True).stdout.decode().strip()


def commit(repo):
    git(repo, 'init', '-q')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'base')
    return git(repo, 'rev-parse', 'HEAD')


def transport(box):
    values = ['a b', '"q"', "it's", '$HOME', '%PATH%', 'x\\', 'пример', '']
    out = box.run(['python3', '-c', 'import json,sys; sys.stdout.buffer.write('
                   'json.dumps(sys.argv[1:]).encode()+sys.stdin.buffer.read())', *values],
                  data=b'\0\r\n\xff\x1a').stdout
    need(out == json.dumps(values).encode() + b'\0\r\n\xff\x1a', 'arguments and binary data arrive unchanged')
    need(box.run(['sh', '-c', 'exit 37'], check=False).returncode == 37, 'exit codes are returned')
    mounts = box.run(['cat', '/proc/mounts']).stdout.decode()
    shared = [m for m in mounts.splitlines() if m.split()[2] in ('9p', 'virtiofs', 'fuse.sshfs', 'drvfs')
              and not m.split()[1].startswith(('/usr/lib/wsl', '/init', '/mnt/lima-cidata'))]
    need(not shared, f'no host folders are shared {shared}')
    if sys.platform == 'win32':
        need(box.run(['sh', '-c', 'command -v cmd.exe'], check=False).returncode, 'Windows programs are not on PATH')


def sandbox(box, tmp):
    repo, task = tmp / 'repo', tmp / 'task'
    repo.mkdir()
    for name in ('sums.py', 'test_sums.py', 'README.md'):
        (repo / name).write_bytes((ROOT / 'examples/demo' / name).read_bytes())
    head = commit(repo)
    vm('prepare', repo, task, '--include', 'sums.py', '--check-include', 'test_sums.py', '--task', 'Fix "sums" $now',
       '--check', 'PYTHONPATH=. python -B -m unittest discover -s /checks -v')
    need(vm('export', task, code=None)[0], 'the failing check is reported')
    box.run(['tee', tasks.load(task)[0] + '/workspace/sums.py'], root=True,
            data=b'def total(a, b):\n    return a + b\n')
    vm('export', task)
    done = [p for p in task.glob('result-*') if json.loads((p / 'result.json').read_text())['test_exit'] == 0]
    need(len(done) == 1, 'the fixed check passes')
    need(json.loads((done[0] / 'result.json').read_text())['source_commit'] == head, 'the receipt names our commit')
    git(repo, 'apply', '--check', str(done[0] / 'changes.patch'))
    vm('remove', task)


def autopilot(box, tmp):
    for kind in ('folder', 'git'):
        source, out = tmp / ('auto-' + kind), tmp / ('out-' + kind)
        source.mkdir()
        (source / 'app.py').write_bytes(b'print("old")\n')
        head = commit(source) if kind == 'git' else None
        plan = dict(source=str(source), source_kind=kind, files=['app.py'], editable=['app.py'],
                    executor=['python', '-c', 'from pathlib import Path; p=Path("app.py"); '
                                              'p.write_text(p.read_text().replace("old","new"))'],
                    regression=True, checks=[dict(id='greeting', argv=['python', 'app.py'], stdout='new\n')])
        (tmp / 'plan.json').write_text(json.dumps(plan), encoding='utf-8')
        listing = ['sh', '-c', 'ls "$HOME/.dot-sandbox-vm/autopilot/autopilot/exports" 2>/dev/null || true']
        before = set(box.run(listing).stdout.decode().split())
        vm('autopilot', 'start', 'demo-' + kind, '--config', tmp / 'plan.json', '--goal', 'Change it')
        vm('autopilot', 'run', '--all', '--json')
        key, = set(box.run(listing).stdout.decode().split()) - before
        vm('autopilot', 'export', key, out)
        need('+print("new")' in (out / 'changes.patch').read_text(), kind + ' Autopilot task returns a patch')
        need(kind == 'folder' or json.loads((out / 'source.json').read_text()) == dict(source_commit=head),
             kind + ' Autopilot source is recorded')


def mcp(tmp):
    source, task = tmp / 'mcp-source', tmp / 'mcp'
    source.mkdir()
    (source / 'app.py').write_bytes(b'print("hello")\n')
    vm('mcp-prepare', source, task, '--file', 'app.py', data=b'1\ny\n')
    hello = dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='t', version='1'))
    _, out = vm('mcp-serve', task, data=b''.join(json.dumps(dict(jsonrpc='2.0', **m)).encode() + b'\n' for m in (
        dict(id=1, method='initialize', params=hello), dict(method='notifications/initialized'),
        dict(id=2, method='tools/call', params=dict(name='read_file', arguments=dict(path='app.py'))))))
    replies = [json.loads(line) for line in out.splitlines()]
    need(b'\r' not in out and any(r.get('id') == 2 and 'hello' in json.dumps(r) for r in replies),
         'the MCP server answers over clean stdio')


def media(box):
    import media073_mp4
    box.run(['sh', '-c', 'ffmpeg -y -v error -f lavfi -i testsrc=size=160x120:rate=10:duration=1 '
                         '-c:v libx264 -pix_fmt yuv420p /tmp/clip.mp4'])
    raw = box.run(['cat', '/tmp/clip.mp4']).stdout
    locked = box.run([*workers.LOCKED, 'sh', '-c', 'id -u; id -G; test -w /var/run/docker.sock || echo refused'],
                     **workers.PARSER).stdout.decode().split()
    need(locked == ['65534', '65534', 'refused'], 'file parsers cannot use Docker')
    data, _ = media073_mp4.prepare(raw, False)
    need(data[4:8] == b'ftyp', 'MP4 cleanup')
    urls, _ = media073_mp4.prepare(raw, False, extract=True)
    need(len(urls) == 6, 'MP4 frames')
    import documents070
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/'
                   'main"><w:body><w:p><w:r><w:t>hello</w:t></w:r></w:p></w:body></w:document>')
    need('hello' in json.dumps(documents070._run('docx', stream.getvalue())['parts']), 'DOCX text')


def main():
    if sys.argv[1:] != ['--create-vm']:
        raise SystemExit(__doc__)
    box = guest.Guest(cli.backend(cli.host()))
    try:
        need(box.backend.version() is None, 'no VM exists yet')
    except VMError as exc:
        print('No VM yet:', exc)
    vm('setup', code=2)
    if sp.call([*CLI, 'setup', '--yes']):
        raise SystemExit('FAILED: setup')
    vm('status')
    transport(box)
    # The runner's temp folder can be behind a link, which the project checks refuse.
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(os.path.realpath(folder))
        sandbox(box, tmp)
        autopilot(box, tmp)
        mcp(tmp)
    media(box)
    print('All VM checks passed.')


if __name__ == '__main__':
    main()
