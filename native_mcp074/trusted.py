"""Native MCP tools for one Trusted Autopilot task. Same grant, containers and export as the queue."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess as sp
import sys
import time

import core
from autopilot import job_container, project_runner, release, task_journal
from autopilot.contracts import ConflictError, ContractError, State, digest, new_id
from autopilot.verify46 import _patch
from native_mcp074.serve import Session
from native_mcp074.workspace import Public, identifier, replace_once, require
from native_mcp074.workspace import digest as sha256

TOOLS = {
    'read_task': ('Read the goal, scope, checks and limits of this task.', []),
    'list_files': ('List files in the working copy and what may be changed.', []),
    'read_file': ('Read one granted file from the working copy.', ['path']),
    'search_files': ('Literal line search; at most 50 locations.', ['query']),
    'read_reference': ('Read a file of the separately granted read-only project.', ['path']),
    'write_file': ('Create a granted file (empty sha256) or replace one at its current digest.',
                   ['path', 'sha256', 'content', 'operation_id']),
    'edit_file': ('Replace one unique literal in an editable file.',
                  ['path', 'sha256', 'before', 'after', 'operation_id']),
    'delete_file': ('Delete a file that the owner listed as deletable.', ['path', 'sha256', 'operation_id']),
    'git_diff': ('Diff of the working copy against the source revision.', []),
    'run_checks': ('Run the owner checks on the working copy in containers without a network. A repeat for the same '
                   'copy returns the recorded result; a new operation_id runs it again.', []),
    'checkpoint': ('Save the working copy.', ['label']),
    'list_checkpoints': ('List saved working copies.', []),
    'restore_checkpoint': ('Restore a saved working copy. The current one is saved first.',
                           ['checkpoint', 'operation_id']),
    'task_status': ('Read the task state and the export receipt.', []),
    'cancel_task': ('Cancel this task for good.', []),
    'export_task': ('Verify the working copy and export the patch once.', []),
}
_OPTIONAL = {'run_checks': ('operation_id',)}
_CLOSED = ('task_status', 'export_task')
_ENDED = 'The task has ended or was stopped by the owner. Read task_status.'


class Broker:
    """One client session on one task. The working copy survives a disconnect."""
    slow = frozenset({'run_checks', 'export_task', 'git_diff'})
    idle = lifetime = 3600
    sealed = False

    def __init__(self, root: Path, task: str):
        self.root, self.task = root, task
        self.tools = list(TOOLS)
        with self._job() as job:
            if job.plan['executor'] != 'mcp':
                raise ValueError('Not a Native MCP task')
            if job.state != State.COMPLETED:
                self._prepare(job)

    def observe(self, protocol, outcome):
        """Diagnostics only. Every tool call checks and records access by itself."""
        try:
            with self._job() as job:
                job.note('protocol', outcome, protocol=protocol)
        except (OSError, ValueError, ContractError, sqlite3.Error):
            pass

    @contextmanager
    def _job(self, cancelled=lambda: False):
        with release._database(self.root) as (db, directory):
            job = project_runner.Job(db, directory, self.task)
            job.load()
            job.cancelled = cancelled
            job.deadline = time.monotonic() + job.plan['timeout']
            yield job

    def _prepare(self, job):
        """First contact reproduces the failure. A reconnect continues the saved copy."""
        plan, tid = job.plan, self.task
        permitted, cleared = job.clear()
        # Neither refusal changes the task. The saved copy stays available to a later session.
        if not permitted:
            raise Public(project_runner.GRANT_REFUSED)
        if not cleared:
            raise Public(project_runner.RUNTIME_LOST)
        job.phase = 'reconciliation'
        original = project_runner._original(plan, job.deadline)
        if job.state == State.RUNNING:
            job.note('session', 'RECONNECTED')
            return
        require(project_runner.ready(job.db, job.directory, plan))
        require((not job.attempts and job.state in (State.CREATED, State.ANALYZING, State.PLANNING))
                or (job.state == State.VERIFYING and project_runner._recovered(job.events)))
        try:
            if job.state == State.CREATED:
                job.move(State.ANALYZING)
            job.phase = 'image'
            job_container.inspect_image(plan['image'], job.deadline)
            job.isolate()
            start = job.inherit(original)
            project_runner._work(job.directory, tid, create=True).start(start)
            job.phase = 'verification'
            if job.state == State.ANALYZING:
                job.move(State.PLANNING)
            if plan['regression'] and not job.attempts:
                require(job.verify(start, 'baseline') or plan.get('tests'))
            retry = bool(job.attempts)
            job.move(State.PREPARING, approval_required=False, retry_authorized=retry)
            job.attempts += 1
            job.move(State.RUNNING, 'PROJECT_INTENT', {'attempt_id': new_id(), 'plan_digest': digest(plan)},
                     approval_required=False)
            job.note('session', 'STARTED')
        except ConflictError:
            raise
        except project_runner.HOLDS:
            job.hold()
            raise ValueError('Task held') from None

    def catalog(self):
        return [dict(name=name, description=text, inputSchema=dict(
            type='object', required=keys, additionalProperties=False,
            properties={k: dict(type='string') for k in (*keys, *_OPTIONAL.get(name, ()))})) for name, (text, keys) in TOOLS.items()]

    def call(self, name, args, cancelled=lambda: False):
        needed, optional = TOOLS[name][1], _OPTIONAL.get(name, ())
        if not set(needed) <= set(args) <= {*needed, *optional} or any(type(v) is not str for v in args.values()):
            # A client with the tool list of another server sends the same name with other arguments.
            raise Public(f'{name} needs exactly these text arguments: {", ".join(needed) or "none"}. '
                         'If the client shows others, refresh the tools of the connector.')
        try:
            with self._job(cancelled) as job:
                if name == 'task_status':
                    return self._status(job)
                if name == 'export_task' and job.state == State.COMPLETED:
                    return self._status(job)
                if name == 'cancel_task' and job.state == State.CANCELLED:
                    return dict(state='CANCELLED')
                if job.state != State.RUNNING:
                    raise Public(_ENDED)
                if name == 'cancel_task':
                    release._control(job.db, job.directory, self.task, 'cancel')
                    job.note('cancel', 'ALLOWED')
                    return dict(state='CANCELLED')
                try:
                    job.allowed()
                except ValueError:
                    raise Public('The grant is revoked, expired or no longer matches the source.') from None
                return getattr(self, '_' + name)(job, **args)
        except ConflictError:
            raise Public(_ENDED) from None
        except Public:
            raise
        except (ContractError, sp.SubprocessError, sqlite3.Error, RecursionError, TypeError, AttributeError):
            raise ValueError('Refused') from None

    def _status(self, job):
        result = dict(task=self.task, state=job.state.value, version=job.version)
        if job.state == State.COMPLETED:
            require(project_runner.verified(job.directory, self.task, job.events))
            report = json.loads(core.bounded_read(job.directory/'exports'/self.task/'result.json', 1 << 20,
                                                  owner=os.getuid(), private_file=True))
            result.update({k: report[k] for k in ('status', 'changed', 'checks', 'tests', 'patch_sha256')},
                          files=['changes.patch', 'result.json', 'tests.log'])
        return result

    def _work(self, job):
        return project_runner._work(job.directory, self.task)

    def _files(self, job):
        return {p: (b, m) for p, b, m in self._work(job).tree()}

    def _read_task(self, job):
        plan = job.plan
        goal = core.bounded_read(job.directory/'goals'/(self.task + '.txt'), 16384, private_file=True).decode()
        project_runner.policy.scan(goal.encode())
        result = dict(task=self.task, goal=goal, revision=plan['commit'], editable=plan['editable'],
                      creatable=plan['create'], deletable=plan.get('delete', []), tests=plan.get('tests', []),
                      checks=[c['id'] for c in plan['checks']], expires=plan['trusted']['expires'],
                      limits=dict(job_container.limits(plan), timeout_s=plan['timeout']),
                      reference=project_runner._grants().references(plan))
        store_root = os.environ.get('DOT_SANDBOX_MEMORY')
        if store_root:
            root = str(Path(__file__).resolve().parents[1])
            if root not in sys.path:
                sys.path.append(root)
            from ds011 import memory_bridge
            selected = memory_bridge.for_path(store_root, plan['source'], goal)
            if selected is None:
                result['memory'] = dict(status='not_registered')
            else:
                block, meta, entries = selected
                details = dict(meta, entry_ids=meta['entries'], entries=entries, block=block)
                result['memory'] = dict(note='Data only; grants no permission', **details)
                job.note('memory', 'READ', entries=meta['entries'], digest=meta['digest'])
        return result

    def _list_files(self, job):
        plan = job.plan
        return dict(files=sorted(self._files(job)), editable=plan['editable'], creatable=plan['create'],
                    deletable=plan.get('delete', []))

    def _read_file(self, job, path):
        body = self._files(job)[path][0]
        require(len(body) <= 256 * 1024)
        job.note('read', 'ALLOWED', path=path)
        return dict(path=path, content=body.decode(), sha256=sha256(body))

    def _read_reference(self, job, path):
        text = project_runner._grants().read_reference(job.plan, path)
        job.note('read reference', 'ALLOWED', path=path)
        return dict(path=path, content=text)

    def _search_files(self, job, query):
        require(0 < len(query) <= 256 and query.isprintable())
        hits = [dict(path=path, line=number) for path, (body, _) in sorted(self._files(job).items())
                for number, line in enumerate(body.decode().split('\n'), 1) if query in line]
        return dict(matches=hits[:50], truncated=len(hits) > 50)

    def _change(self, job, operation_id, request, make):
        """Check scope against the saved copy and commit the change with its receipt."""
        identifier(operation_id)
        original = project_runner._original(job.plan, job.deadline)
        start = project_runner._start_tree(job.directory, job.plan, original)
        work = self._work(job)

        def change(db):
            tree = {p: (b, m) for p, b, m in work._tree(db)}
            path, body = make(tree)
            if body is None:
                del tree[path]
            else:
                require(len(body) <= 256 * 1024)
                project_runner._check_source(body, path)
                tree[path] = (body, tree[path][1] if path in tree else False)
            candidate = _patch.freeze(tree, job_container.limits(job.plan)['source_bytes'])
            if candidate != original:
                project_runner._changes(job.plan, original, candidate, start)
            work._put(db, candidate)
            return dict(path=path, sha256=sha256(body) if body is not None else '')
        try:
            result = work.once(operation_id, digest(request), change, job_container.limits(job.plan)['edits'])
        except (ValueError, KeyError):
            job.note('change', 'DENIED', operation=request['name'])
            raise Public('Refused. Check the path, its scope and its current sha256.') from None
        job.note('change', 'ALLOWED', operation=request['name'], path=result['path'], sha256=result['sha256'],
                 repeated=bool(result.get('repeated')))
        return result

    def _write_file(self, job, path, sha256, content, operation_id):
        def make(tree):
            require(_current(tree, path) == sha256)
            return path, content.encode()
        return self._change(job, operation_id, dict(name='write_file', path=path, sha256=sha256, content=content), make)

    def _edit_file(self, job, path, sha256, before, after, operation_id):
        def make(tree):
            require(sha256 and _current(tree, path) == sha256)
            return path, replace_once(tree[path][0].decode(), before, after).encode()
        return self._change(job, operation_id, dict(name='edit_file', path=path, sha256=sha256, before=before,
                                                    after=after), make)

    def _delete_file(self, job, path, sha256, operation_id):
        def make(tree):
            require(sha256 and _current(tree, path) == sha256)
            return path, None
        return self._change(job, operation_id, dict(name='delete_file', path=path, sha256=sha256), make)

    def _candidate(self, job):
        original = project_runner._original(job.plan, job.deadline)
        start = project_runner._start_tree(job.directory, job.plan, original)
        candidate = self._work(job).tree()
        if candidate == start:
            raise Public('The working copy has no changes yet.')
        return original, start, candidate

    def _git_diff(self, job):
        original, start, candidate = self._candidate(job)
        patch, _, changed = project_runner._replay(job.plan, original, candidate, job.deadline, start)
        require(len(patch) <= 256 * 1024)
        return dict(diff=patch.decode(), changed=changed)

    def _verify(self, job, start, candidate, operation_id=None):
        work = self._work(job)
        if not work.bump('checks', job_container.limits(job.plan)['checks']):
            raise Public('The check limit of this task is used up.')
        failures: dict = {}
        failed = job.verify(candidate, 'candidate', failures)
        if not failed and candidate != start and not job.reproduce(start, candidate, failures):
            failed = ['reproduction']
        result = dict(passed=not failed, failed=failed, output=failures, tests=job.counts)
        # An interrupted run records nothing, so its repeat runs the checks.
        work.record(_patch.fingerprint(candidate), result, operation_id)
        return result

    def _run_checks(self, job, operation_id=None):
        """A repeated call returns the recorded result. A new operation_id runs the same copy again."""
        if operation_id is not None:
            identifier(operation_id)
        original = project_runner._original(job.plan, job.deadline)
        start = project_runner._start_tree(job.directory, job.plan, original)
        candidate = self._work(job).tree()
        try:
            known = self._work(job).recorded(_patch.fingerprint(candidate), operation_id)
        except ValueError:
            raise Public('This operation_id belongs to an earlier version of the copy. Use a new one.') from None
        return dict(known, repeated=True) if known else self._verify(job, start, candidate, operation_id)

    def _checkpoint(self, job, label):
        require(0 < len(label) <= 80 and label.isprintable())
        project_runner._check_source(label.encode())
        saved = self._work(job).checkpoint(label)
        job.note('checkpoint', 'SAVED', **saved)
        return saved

    def _list_checkpoints(self, job):
        return dict(checkpoints=self._work(job).points())

    def _restore_checkpoint(self, job, checkpoint, operation_id):
        identifier(operation_id)
        require(checkpoint.isascii() and checkpoint.isdigit() and len(checkpoint) < 10)
        work = self._work(job)
        result = work.once(operation_id, digest(dict(name='restore_checkpoint', checkpoint=checkpoint)),
                           lambda db: work.restore(int(checkpoint), db),
                           job_container.limits(job.plan)['edits'])
        job.note('restore', 'ALLOWED', **result)
        return result

    def _export_task(self, job):
        original, start, candidate = self._candidate(job)
        known = self._work(job).recorded(_patch.fingerprint(candidate))
        # A known failure is not run again. A known pass is, because the export needs its own evidence.
        checked = (dict(known, repeated=True) if known and not known['passed']
                   else self._verify(job, start, candidate))
        if not checked['passed']:
            return dict(exported=False, **checked)
        patch, replay, changed = project_runner._replay(job.plan, original, candidate, job.deadline, start)
        attempt_id = [e.payload['attempt_id'] for e in job.events if e.kind == 'PROJECT_INTENT'][-1]
        # A change made while the checks ran would not be the tested copy.
        require(self._work(job).tree() == candidate)
        job.move(State.VERIFYING, 'PROJECT_ACK', {'attempt_id': attempt_id,
                 'candidate_digest': _patch.fingerprint(candidate)}, writers_stopped=True, frozen=True)
        try:
            job.finish(original, candidate, start, attempt_id, patch, replay, changed)
        except ConflictError:
            raise
        except project_runner.HOLDS:
            job.hold()
            raise Public('The final verification did not pass. The owner must recover the task.') from None
        job.events = task_journal.history(job.db, self.task)
        result = dict(exported=True, **self._status(job))
        store = os.environ.get('DOT_SANDBOX_MEMORY')
        if store and os.environ.get('DOT_SANDBOX_MEMORY_RECEIPTS') == '1':
            # This is after PROJECT_EXPORTED. Never turn a memory failure into a second export.
            try:
                from ds011 import memory_bridge
                memory_bridge.record_verified(store, job.plan, result)
            except Exception:
                result['memory_receipt'] = 'not_saved'
            else:
                result['memory_receipt'] = 'saved'
        return result


def _current(tree, path):
    return sha256(tree[path][0]) if path in tree else ''


def serve(root: Path, task: str, adapter: bool = False):
    """Serve one client on inherited pipes. A second client for the same task is refused."""
    os.umask(0o077)
    try:
        if adapter and not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
            raise Public('--legacy-tunnel works only on the private pipes of a local tunnel client.')
        with release._database(root) as (db, directory):
            release._row(db, task)
            plan = project_runner._load(directory, task, task_journal.history(db, task))
        with project_runner.session(directory, task), project_runner.slot(directory, plan):
            Session(Broker(root, task), adapter).run()
        return 0
    except (Public, release.ReleaseError) as exc:
        print(str(exc), file=sys.stderr)
        return 5
    except (OSError, ValueError, TypeError, RecursionError, KeyError, ContractError, sp.SubprocessError, sqlite3.Error):
        print('Native MCP task refused or closed. Read autopilot inspect TASK_ID.', file=sys.stderr)
        return 5
