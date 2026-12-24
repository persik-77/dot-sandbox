"""Prepare, run and export disposable tasks. The original project stays on the host."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp

import policy

from . import VMError, transfer
from .guest import STATE, task_id

MARKER = 'vm-task.json'


def selected(repo, revision, names, *, absent=()):
    """Read only the named committed files, so nothing else reaches the VM."""
    repo = Path(repo).resolve(strict=True)
    # As in dot.py: a partial clone must not contact its remote or run its helpers.
    env = {**{k: v for k, v in os.environ.items() if not k.startswith('GIT_')},
           'GIT_ALLOW_PROTOCOL': '', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_NO_LAZY_FETCH': '1'}

    def git(*args):
        result = sp.run(['git', '--no-replace-objects', '-c', 'safe.directory=' + repo.as_posix(),
                         '-c', 'core.hooksPath=' + os.devnull, '-C', str(repo), *args],
                        capture_output=True, env=env)
        if result.returncode:
            raise VMError('git', 'Cannot read the requested revision or file: ' + ascii(args[-1]))
        return result.stdout
    commit = git('rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    for name in absent:
        if git('ls-tree', '-z', '--full-tree', commit, '--', ':(literal)' + name):
            raise VMError('exists', 'A file to create already exists: ' + ascii(name))
    files = []
    for name in names:
        transfer.relative(name)
        row = git('ls-tree', '-z', '--full-tree', commit, '--', ':(literal)' + name)
        head, _, path = row.rstrip(b'\0').partition(b'\t')
        fields = head.split()
        if path != name.encode() or len(fields) != 3 or fields[0] not in (b'100644', b'100755'):
            raise VMError('git', 'Select regular committed files only: ' + ascii(name))
        data = git('cat-file', 'blob', fields[2].decode())
        try:
            policy.scan_file(name, data)
        except ValueError as exc:
            raise VMError('secret', f'Not copied to the VM: {ascii(name)}: {exc}') from None
        files.append((name, data, fields[0] == b'100755'))
    return commit, files


def prepare(guest, repo, target, *, include, check_include=(), task, check, revision='HEAD', extra=()):
    target = Path(target).absolute()
    if target.exists():
        raise VMError('exists', 'Choose a new task folder')
    commit, files = selected(repo, revision, [*include, *check_include])
    facts = guest.probe()
    if not facts['ready']:
        raise VMError('not_ready', 'The VM is not ready: ' + '; '.join(facts['problems']))
    gid = facts['gid']
    source = guest.install()
    key = secrets.token_hex(16)
    base = f'{STATE}/tasks/{key}'
    guest.write(files, base + '/input', root=True)
    try:
        git = ['git', '-C', base + '/input', '-c', 'user.name=Dot Sandbox',
               '-c', 'user.email=sandbox@example.invalid']
        guest.run([*git, 'init', '-q', '--template='], root=True)
        guest.run([*git, 'add', '--all', '--force'], root=True)
        guest.run([*git, 'commit', '-qm', 'Selected files from ' + commit], root=True)
        command = ['python3', '-IB', source + '/dot.py', 'prepare', base + '/input', base + '/task']
        for flag, names in (('--include', include), ('--check-include', check_include)):
            for name in names:
                command.append(f'{flag}={name}')
        command += ['--from-commit=' + commit, '--task=' + task, '--check=' + check, *extra]
        if gid:
            command.append(f'--operator-gid={gid}')
        guest.run(command, root=True)
        target.mkdir(mode=0o700)
        with open(target / MARKER, 'x', encoding='utf-8') as f:
            json.dump(dict(schema=1, id=key, source=source, commit=commit, files=list(include)), f, indent=2)
    except BaseException:
        guest.run(['rm', '-rf', '--', base], root=True, check=False)
        raise
    return target


def load(target):
    try:
        data = json.loads((Path(target) / MARKER).read_text(encoding='utf-8'))
        key, source = task_id(data['id']), data['source']
        if data['schema'] != 1 or not source.startswith(STATE + '/src/'):
            raise KeyError
        task_id(source.removeprefix(STATE + '/src/'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, VMError):
            raise
        raise VMError('bad_task', 'This folder is not a VM task created by this tool') from None
    return f'{STATE}/tasks/{key}/task', source


def export(guest, target, *, resume=False):
    """Run the protected checks in the VM and copy back the patch, log and receipt."""
    task, source = load(target)
    command = ['python3', '-IB', source + '/dot.py', 'export', task] + (['--resume'] if resume else [])
    result = guest.run(command, root=True, timeout=300, check=False)
    text = result.stdout.decode('utf-8', 'replace')
    # Use the result this run reported. An older one must never stand in for a failed run.
    found = re.findall(re.escape(task) + r'/(result-[A-Za-z0-9_]+)', text)
    if not found:
        detail = result.stderr.decode('utf-8', 'replace').strip()[-2000:]
        raise VMError('export', 'No result was produced: ' + detail)
    name = found[-1]
    out = Path(target) / name
    if not out.exists():
        payload = guest.run(['tar', '-C', f'{task}/{name}', '-cf', '-', '.'], root=True).stdout
        partial = out.with_name('.partial-' + secrets.token_hex(8))
        transfer.unpack(payload, partial)
        os.rename(partial, out)
    return out, result.returncode, text


def connect(guest, target):
    task, source = load(target)
    return guest.attach(['python3', '-IB', source + '/dot.py', 'connect', '--task', task], tty=True)


def remove(guest, target):
    """Delete only the VM copy. Exported results stay on the host."""
    task, _ = load(target)
    guest.run(['rm', '-rf', '--', task.removesuffix('/task')], root=True)
    (Path(target) / MARKER).unlink()
