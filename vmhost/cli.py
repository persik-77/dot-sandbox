"""dot-sandbox vm: use the Linux features of Dot Sandbox from macOS or Windows."""
import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vmhost import VMError, features, setup, tasks, workers
from vmhost.guest import Guest


def host():
    return {'win32': 'windows', 'darwin': 'macos'}.get(sys.platform, 'linux')


def backend(name):
    """Platform backends register here. Linux needs none."""
    if name == 'linux':
        raise VMError('not_needed', 'Linux runs these features directly; use dot-sandbox without vm')
    if name == 'windows':
        from vmhost.wsl import Backend
        return Backend()
    if name == 'macos':
        from vmhost.lima import Backend
        return Backend()
    raise VMError('missing_vm', f'No Linux VM backend is available for {name} yet')


def parser():
    p = argparse.ArgumentParser(prog='dot-sandbox vm', description=__doc__)
    sub = p.add_subparsers(dest='operation', required=True)
    sub.add_parser('status', help='show which features run where and what is missing')
    a = sub.add_parser('setup', help='create the VM; shows the plan first and needs --yes')
    a.add_argument('--yes', action='store_true')
    a = sub.add_parser('autopilot', help='start|export here; run, status, inspect and others pass through')
    a.add_argument('args', nargs=argparse.REMAINDER)
    a = sub.add_parser('mcp-prepare', help='review and copy selected files for one MCP task')
    a.add_argument('source', type=Path)
    a.add_argument('target', type=Path)
    a.add_argument('--file', action='append', required=True)
    a.add_argument('--edit', action='append', default=[])
    a.add_argument('--check', action='append', choices=('compile', 'unittest'), default=[])
    a.add_argument('--with-task', action='store_true')
    a = sub.add_parser('mcp-serve', help='stdio command for an MCP client')
    a.add_argument('target', type=Path)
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


def autopilot(guest, args):
    if args[:1] == ['start']:
        p = argparse.ArgumentParser(prog='dot-sandbox vm autopilot start')
        p.add_argument('name')
        p.add_argument('--config', required=True, type=Path)
        p.add_argument('--goal', required=True)
        a = p.parse_args(args[1:])
        return workers.autopilot_start(guest, a.name, a.config, a.goal)
    if args[:1] == ['export']:
        p = argparse.ArgumentParser(prog='dot-sandbox vm autopilot export')
        p.add_argument('task')
        p.add_argument('target', type=Path)
        a = p.parse_args(args[1:])
        workers.autopilot_export(guest, a.task, a.target)
        print('Copied to:', a.target)
        return 0
    return workers.autopilot(guest, args or ['status'])


def status(name):
    report = {'host': name, 'features': {k: v.get(name, 'native') for k, v in features.MATRIX.items()}}
    try:
        vm = Guest(backend(name))
        vm.backend.check()
        report['vm'] = vm.probe()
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
            if a.operation == 'setup':
                return setup.run(guest, yes=a.yes, wsl=name == 'windows')
            guest.backend.check()
        features.require_guest({'autopilot': 'autopilot', 'mcp-prepare': 'mcp',
                                'mcp-serve': 'mcp'}.get(a.operation, 'sandbox'), name)
        if a.operation == 'autopilot':
            return autopilot(guest, a.args)
        if a.operation == 'mcp-prepare':
            options = [f'{flag}={v}' for flag, values in (('--edit', a.edit), ('--check', a.check))
                       for v in values] + ['--with-task'] * a.with_task
            return workers.mcp_prepare(guest, a.source, a.target, a.file, options)
        if a.operation == 'mcp-serve':
            return workers.mcp_serve(guest, a.target)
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
    except (ValueError, OSError) as exc:
        print('dot-sandbox vm:', exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
