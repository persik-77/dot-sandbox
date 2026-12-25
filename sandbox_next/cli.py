"""Local owner operations. Enrollment never issues a grant or starts a process."""
import json
import os
import sys


def clean(path, data):
    import policy
    policy.scan_file(path, data)
    return True


def main(operation, args):
    if operation == 'playground':
        from .guides import main as guide
        return guide(args)
    if operation == 'permissions':
        from .preview import main as preview
        return preview(args)
    if not args or args == ['--help']:
        print('projects ABSOLUTE_PRIVATE_STATE_DIR init | doctor [IMAGE_ID] | list | add/add-git NAME ABSOLUTE_ROOT FILE... | manifest NAME | grant/reference NAME REVISION ACTOR TASK TTL MODE FILE... [--create FILE...] [--delete FILE...] | scope/reference-scope NAME ACTOR TASK OP FILE | plan NAME ACTOR TASK write FILE | enqueue NAME ACTOR TASK FILE IMAGE_ID STDOUT_SHA256 | drain | export-copy TASK | run-copy NAME ACTOR TASK FILE IMAGE_ID STDOUT_SHA256 | check-copy NAME ACTOR TASK FILE | revoke/revoke-reference TASK | stop task TASK, executor ACTOR or all | allow executor ACTOR or all | activity [TASK]')
        return 0
    try:
        if os.name != 'posix' or len(args) < 2:
            raise ValueError
        from .registry import Registry
        directory, action, *rest = args
        owner = 'uid-' + str(os.geteuid())
        ports = dict(sanitizer=clean, copy_gate=lambda *_: False)
        if action == 'doctor' and len(rest) <= 1:
            from .doctor import report
            result = report(directory, owner, ports, *rest)
            print(json.dumps(result, sort_keys=True))
            return 0 if result['trusted_ready'] else 3
        if action == 'init' and not rest:
            Registry.initialize(directory, owner, **ports)
            result = {'initialized': True}
        else:
            book = Registry(directory, owner, **ports)
            if action in ('enqueue','drain','export-copy'):
                from .queue_run import command
                result = command(book, action, rest)
                if action == 'export-copy':
                    return 0
            elif action == 'list' and not rest:
                result = book.list_projects()
            elif action in ('add', 'add-git') and len(rest) >= 3:
                result = book.register(rest[0], rest[1], rest[2:], kind='git' if action == 'add-git' else 'folder')
            elif action in ('grant', 'reference') and len(rest) >= 7:
                import time
                alias, revision, actor, task, ttl, mode, *names = rest
                files, extra, target = [], dict(create=[], delete=[]), None
                for name in names:
                    if name in ('--create', '--delete'):
                        target = extra[name[2:]]
                    else:
                        (files if target is None else target).append(name)
                if not ttl.isascii() or not ttl.isdigit() or not 1 <= int(ttl) <= 3600:
                    raise ValueError
                now = int(time.time())
                values = dict(actor=actor, task=task, project=alias, revision=revision,
                              expires=now + int(ttl), paths=files, now=now)
                if action == 'reference' and mode == 'read' and not any(extra.values()):
                    result = book.issue_secondary(**values)
                elif action == 'grant' and mode in ('read', 'edit-copy'):
                    result = book.issue(operations=['read'] if mode == 'read' else ['read','write'],
                                        **values, **extra)
                else:
                    raise ValueError
            elif action == 'run-copy' and len(rest) == 6:
                from .executor import run
                result = run(book, *rest)
            elif action == 'check-copy' and len(rest) == 4:
                from .owner_check import review
                result = review(book, *rest)
            elif action == 'revoke-reference' and len(rest) == 1:
                book.revoke_secondary(rest[0])
                result = {'reference_revoked': True}
            elif action in ('scope', 'reference-scope', 'plan') and len(rest) == 5:
                import time
                inspect = book.inspect_reference if action == 'reference-scope' else book.inspect_primary
                grant, request, before = inspect(*rest, now=int(time.time()))
                result = dict(execution_authorized=False, request=request,
                              before_sha=before, expires=grant['expires'])
                if action == 'plan':
                    from .operator import compile_plan
                    raw = sys.stdin.buffer.read(4097)
                    if len(raw) > 4096:
                        raise ValueError
                    pairs = json.loads(raw, object_pairs_hook=list)
                    evidence = dict(pairs)
                    if not raw.lstrip().startswith(b'{') or len(pairs) != 4 or set(evidence) != {
                            'after_sha', 'patch_sha', 'tests_sha', 'test_receipt_sha'}:
                        raise ValueError
                    evidence.update(target='disposable-copy', before_sha=before,
                                    source_sha=grant['revision'])
                    result['plan'] = json.loads(compile_plan(grant, request, evidence))
                    result['evidence_verified'] = False
            elif action == 'revoke' and len(rest) == 1:
                book.revoke(rest[0])
                result = {'revoked': True}
            elif action in ('stop', 'allow') and rest in (['all'], ['executor', *rest[1:2]], ['task', *rest[1:2]]):
                from .project_grant import allow, stop
                result = (stop if action == 'stop' else allow)(book, *rest)
            elif action == 'activity' and len(rest) <= 1:
                from .project_grant import activity
                result = activity(book, *rest)
            elif action == 'manifest' and len(rest) == 1:
                result = book.manifest(rest[0])
            else:
                raise ValueError
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        print('Project command refused. Check the private state directory, file selection and revision.', file=sys.stderr)
        return 2