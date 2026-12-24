"""dot-sandbox vm: use the Linux features of Dot Sandbox from macOS or Windows."""
import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vmhost import VMError, features, tasks
from vmhost.guest import Guest


def host():
    return {'win32': 'windows', 'darwin': 'macos'}.get(sys.platform, 'linux')


def backend(name):
    """Platform backends register here. Linux needs none."""
    if name == 'linux':
        raise VMError('not_needed', 'Linux runs these features directly; use dot-sandbox without vm')
    raise VMError('missing_vm', f'No Linux VM backend is available for {name} yet')


def parser():
    p = argparse.ArgumentParser(prog='dot-sandbox vm', description=__doc__)
    sub = p.add_subparsers(dest='operation', required=True)
    sub.add_parser('status', help='show which features run where and what is missing')
    a = sub.add_parser('prepare', help='copy selected committed files into a new VM task')
    a.add_argument('repo', type=Path)
    a.add_argument('target', type=Path)
    a.add_argument('--revision', default='HEAD')
    a.add_argument('--include', action='append', required=True)
    a.add_argument('--check-include', action='append', default=[])
    a.add_argument('--task', required=True)
    a.add_argument('--check', required=True)
    for name, text in (('export', 'run the checks and copy back the patch'),
                       ('connect', 'connect ChatGPT Dot to a prepared task'),
                       ('remove', 'delete the VM copy and keep exported results')):
        a = sub.add_parser(name, help=text)
        a.add_argument('target', type=Path)
        if name == 'export':
            a.add_argument('--resume', action='store_true')
    return p


def status(name):
    report = {'host': name, 'features': {k: v.get(name, 'native') for k, v in features.MATRIX.items()}}
    try:
        report['vm'] = Guest(backend(name)).probe()
    except VMError as exc:
        report['vm'] = {'ready': False, 'code': exc.code, 'problems': [str(exc)]}
    print(json.dumps(report, indent=2))
    return 0 if name == 'linux' or report['vm']['ready'] else 1


def main(argv=None, *, name=None, guest=None):
    a = parser().parse_args(argv)
    name = name or host()
    try:
        if a.operation == 'status':
            return status(name)
        if guest is None:
            guest = Guest(backend(name))
            features.require_guest('sandbox', name)
        if a.operation == 'prepare':
            print('Task:', tasks.prepare(guest, a.repo, a.target, include=a.include,
                                         check_include=a.check_include, task=a.task,
                                         check=a.check, revision=a.revision))
            return 0
        if a.operation == 'export':
            out, code, text = tasks.export(guest, a.target, resume=a.resume)
            print(text, end='')
            print('Copied to:', out)
            return code
        if a.operation == 'connect':
            return tasks.connect(guest, a.target)
        tasks.remove(guest, a.target)
        return 0
    except (VMError, OSError) as exc:
        print('dot-sandbox vm:', exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
