"""Read-only project-memory retrieval for local request adapters."""
import hashlib
from pathlib import Path

from sandbox import context, memory


class UnknownProject(memory.MemoryError_):
    pass


def _project(store, value):
    projects = store.projects()
    for project in projects:
        if project['id'] == value:
            if store.project(project['path'],create=False) != value:
                raise UnknownProject('worktree identity changed')
            return value
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, TypeError, ValueError):
        raise UnknownProject('project is not registered in this memory store') from None
    for project in projects:
        if Path(project['path']).resolve() == path:
            return store.project(path,create=False)
    raise UnknownProject('project is not registered in this memory store')


def _select(store, project, query, budget_units, max_entries):
    active = store.list(project, scope='project')
    preferred = [entry for entry in active if entry['source'] == 'owner'
                 and entry['kind'] in ('requirement', 'constraint')]
    hits = store.search(project, query, limit=memory.MAX_ENTRIES, scope='project') if query else []
    by_id = {entry['id']: entry for entry in active}
    ordered, seen = [], set()
    for entry in preferred + [by_id[entry['id']] for entry in hits if entry['id'] in by_id]:
        if entry['id'] not in seen:
            seen.add(entry['id'])
            ordered.append(entry)
    selected = []
    block = store.render(selected)
    truncated = False
    if context.utf16_units(block) > budget_units:
        block = ''
        truncated = bool(ordered)
    else:
        for entry in ordered:
            if len(selected) >= max_entries:
                truncated = True
                break
            candidate = selected + [entry]
            rendered = store.render(candidate)
            if context.utf16_units(rendered) > budget_units:
                truncated = True
                break
            selected.append(entry)
            block = rendered
        if len(selected) < len(ordered):
            truncated = True
    meta = dict(project=project, entries=[entry['id'] for entry in selected],
                digest=hashlib.sha256(block.encode()).hexdigest(),
                units=context.utf16_units(block), truncated=truncated)
    return block, meta, selected


def _limits(budget_units, max_entries):
    if type(budget_units) is not int or budget_units < 0:
        raise ValueError('budget_units must be a non-negative integer')
    if type(max_entries) is not int or max_entries < 0:
        raise ValueError('max_entries must be a non-negative integer')


def select(store_root, project_id_or_path, query, *, budget_units=4000, max_entries=20):
    _limits(budget_units, max_entries)
    if not isinstance(query, str):
        raise ValueError('query must be text')
    store = memory.Store(store_root)
    try:
        project = _project(store, project_id_or_path)
        block, meta, _ = _select(store, project, query, budget_units, max_entries)
        return block, meta
    finally:
        store.close()


def record_verified(store_root, plan, receipt):
    """Called only after Trusted verifies its own completed export. Never ingest free text."""
    import re
    if (receipt.get('status')!='PASSED' or not receipt.get('checks') or
            not re.fullmatch('[a-f0-9]{64}',receipt.get('patch_sha256','')) or
            not re.fullmatch('[a-f0-9]{32}',receipt.get('task',''))):
        raise ValueError('verified export required')
    store=memory.Store(store_root)
    try:
        project=store.project(plan['source'],create=False)
        key='export-'+receipt['task']
        text='Trusted export passed %d checks. Patch digest %s.' % (len(receipt['checks']),receipt['patch_sha256'])
        return store.add(project,'checkpoint',text,key=key,source='check',confidence='verified',
                         revision=plan['commit'],worktree=project,retention_days=30,outcome='passed')
    finally:
        store.close()


def for_path(store_root, path, query='', *, budget_units=4000, max_entries=20):
    _limits(budget_units, max_entries)
    store = memory.Store(store_root)
    try:
        try:
            project = store.project(path, create=False)
        except memory.MemoryError_:
            return None
        block, meta, entries = _select(store, project, query, budget_units, max_entries)
        rendered = [store.render([entry]) for entry in entries]
        return block, meta, rendered
    finally:
        store.close()