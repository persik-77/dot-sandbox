"""Host-side workspace consent and client access proof, inside the Core digest."""
from dataclasses import dataclass, field
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import secrets

from core import atomic_json, bounded_read, locked, private, state_root
import policy


class ReadProof:
    def __init__(self,path,answer):
        self.path, self.answer = path, answer
        self.pending = set()

    def ask(self,request):
        params = request.get("params",{})
        if (request.get("method")=="tools/call" and params.get("name")=="read_file"
                and params.get("arguments",{}).get("path")==self.path and request.get("id") is not None):
            self.pending.add(request["id"])

    def accept(self,response):
        key = response.get("id")
        if key not in self.pending:
            return False
        self.pending.remove(key)
        result = response.get("result",{})
        return not result.get("isError") and self.answer in json.dumps(result)


def create(work,image,state):
    import dot
    path = "output/access-"+secrets.token_hex(10)+".txt"
    answer = secrets.token_hex(24)
    result = dot.docker(work,"set -C; test ! -L output && cat > "+path,
                        writable=True,image=image,input_bytes=(answer+"\n").encode())
    if result.returncode:
        raise ValueError("Cannot create the access challenge in disposable output/")
    atomic_json(state/"probe.json",dict(path=path,answer=answer))
    return path


PROFILES = ('read-only', 'review', 'edit', 'autopilot')
_MAX_FILES = 256
_MAX_SAVED = 4096


class Refused(ValueError):
    """No authorization. Only fixed messages or preflighted paths may be shown."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    recipient: str
    profile: str
    checks: tuple[str, ...]
    editable: tuple[str, ...]
    files: tuple[tuple[str, bytes, bool], ...] = field(repr=False)

    @property
    def paths(self):
        return tuple(name for name, _, _ in self.files)


def _names(paths):
    if isinstance(paths, (str, bytes, os.PathLike)):
        raise Refused('Choose an explicit list of relative files.')
    names = []
    for item in paths:
        name = os.fspath(item)
        if (type(name) is not str or not 1 <= len(name.encode()) <= 1024 or not name.isprintable()
                or name.startswith('/') or '\\' in name or ':' in name or name.strip() != name
                or any(p in ('', '.', '..') for p in name.split('/'))
                or name in names or len(names) >= _MAX_FILES):
            raise Refused('Use at most 256 distinct, canonical relative paths.')
        names.append(name)
    return tuple(names)


def _identifier(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', value):
        raise Refused('Provide a public identifier, not credentials.')
    policy.scan(value.encode())
    return value


def _project(root):
    path = Path(root).absolute()
    if '..' in path.parts or path.resolve(strict=True) != path or not path.is_dir():
        raise Refused('Use a real project directory, not an alias.')
    home = Path(os.environ['DOT_HOME']) if 'DOT_HOME' in os.environ else Path.home() / '.local/state/dot-sandbox'
    if not home.is_absolute() or home.resolve() != home or home.is_relative_to(path):
        raise Refused('Keep private Dot state outside the project.')
    return path, home / 'exclusions071' / (hashlib.sha256(os.fsencode(path)).hexdigest() + '.json')


def _key(name):
    return hashlib.sha256(name.encode()).hexdigest()


def _saved(file):
    if not os.path.lexists(file.parent):
        return set()
    if file.parent != private(state_root() / 'exclusions071'):
        raise Refused('Local state changed.')
    try:
        data = json.loads(bounded_read(file, 512 * 1024, owner=os.getuid(), private_file=True))
    except FileNotFoundError:
        return set()
    if (type(data) is not list or len(data) > _MAX_SAVED or
            any(type(h) is not str or not re.fullmatch('[a-f0-9]{64}', h) for h in data)):
        raise Refused('Invalid exclusion list.')
    return set(data)


def _save(file, added, *, reset=False):
    if file.parent != private(state_root() / 'exclusions071'):
        raise Refused('Local state changed.')
    with locked(file.with_suffix('.lock')):
        stored = set() if reset else _saved(file) | added
        if len(stored) > _MAX_SAVED:
            raise Refused('Too many saved exclusions; reset and review again.')
        atomic_json(file, sorted(stored))


def forget_exclusions(root):
    """Clear only this project's exclusions, never the project or other settings."""
    _save(_project(root)[1], set(), reset=True)


def _inspect(read, name):
    try:
        data, mode, version = read(name)
        hits = policy.findings(data)
        if type(hits) is not tuple:
            raise ValueError
        if not hits and (name.casefold().endswith(('.patch', '.diff')) or data.startswith(b'diff --git ')):
            policy.patch_scan(data)
        return data, mode, version, hits
    except Exception:
        raise Refused(f'{ascii(name)}: cannot safely read or scan; change selection or task.') from None


def _ask(prompt):
    return input(prompt).strip().lower()


def _show(names, selected, blocked, flagged):
    for i, name in enumerate(names, 1):
        label = 'excluded' if name not in selected else 'flagged' if name in flagged else 'selected'
        print(f'{i}. {label}: {ascii(name)}')
    print(f'{blocked} policy-excluded (hidden, reserved or sensitive paths)')


def _preview(name, row):
    data, _, _, hits = row
    print(ascii(name))
    if hits:
        # Never try to delimit a multiline key, or leak unflagged parts of it.
        print('[masked: entire file]')
        for line, kind in hits:
            print(f'{ascii(name)}:{line}: {kind}')
    else:
        for pos in range(0, len(data), 4096):
            if pos and _ask('Next page? [y/N] ') != 'y':
                break
            print(ascii(data[pos:pos + 4096].decode('utf-8', 'replace')))


def _review(project, paths, read, required, profile, recipient, checks, editable):
    if type(profile) is not str or profile not in PROFILES:
        raise Refused('Unknown access profile.')
    _identifier(recipient)
    if isinstance(checks, str):
        raise Refused('Use an explicit check list.')
    checks = tuple(_identifier(c) for c in islice(checks, 33))
    if len(set(checks)) != len(checks) or len(checks) > 32 or (checks and profile != 'autopilot'):
        raise Refused('Checks require an explicit Autopilot allowlist.')
    editable = _names(editable)
    if editable and profile not in ('edit', 'autopilot'):
        raise Refused('Profile does not allow edits.')
    required = set(_names(required)) | set(editable)
    names = tuple(n for n in paths if not policy.excluded(n)
                  and n.split('/')[0].casefold() not in ('task.md', 'output')
                  and not policy.findings(n.encode()))
    saved = _saved(project)
    selected = {n for n in names if _key(n) not in saved}
    blocked = len(paths) - len(names)
    if not required.issubset(names) or not names:
        raise Refused('No eligible selection or required file blocked; change selection or task.')
    rows = {}
    total = 0
    while True:
        for name in names:
            if name in selected and name not in rows:
                rows[name] = _inspect(read, name)
                total += len(rows[name][0])
                if total > policy.MAX_TREE:
                    raise Refused('Selection exceeds the preflight limit.')
        flagged = {n for n in selected if rows[n][3]}
        size = sum(len(rows[n][0]) for n in selected)
        print(f'Workspace review\n{len(selected)} files selected · {len(paths) - len(selected)} excluded'
              f' · {len(flagged)} flagged · {size} bytes')
        print('[1] Exclude detected and proceed (Recommended)\n[2] Review detected secrets\n'
              '[3] Review selected files\n[4] Change selection\n[5] Cancel')
        action = _ask('Choice: ')
        if action == '1':
            break
        if action == '2':
            for name in names:
                if name in flagged:
                    _preview(name, rows[name])
        elif action in ('3', '4'):
            _show(names, selected, blocked, flagged)
            if action == '3':
                value = _ask('Preview file number (Enter to return): ')
                if value.isdecimal() and 1 <= int(value) <= len(names):
                    name = names[int(value) - 1]
                    if name in selected:
                        _preview(name, rows[name])
            else:
                value = _ask('Toggle file numbers, reset saved exclusions, or Enter to return: ')
                if value == 'reset':
                    _save(project, set(), reset=True)
                    saved.clear()
                    selected = set(names)
                elif value:
                    for number in value.split():
                        if not number.isdecimal() or not 1 <= int(number) <= len(names):
                            raise Refused('Invalid selection.')
                        selected.symmetric_difference_update((names[int(number) - 1],))
        else:
            raise Refused('Sharing cancelled.')

    for name in names:
        if name in flagged:
            line, kind = rows[name][3][0]
            print(f'Excluded {ascii(name)}:{line}: {kind}')
        elif name not in selected:
            print(f'Excluded {ascii(name)}: project selection')
    if blocked:
        print(f'{blocked} policy-excluded (hidden, reserved or sensitive paths)')
    selected -= flagged
    if not selected or not required.issubset(selected):
        raise Refused('Empty selection or required file excluded; change selection or task.')
    files = []
    for name in names:
        if name in selected:
            current = _inspect(read, name)
            if current != rows[name] or current[3]:
                raise Refused('Selection changed; review again.')
            files.append((name, current[0], current[1]))
    added = {_key(n) for n in names if n not in selected} - saved
    remember = added and _ask('Remember exclusions for this project? [y/N] ') == 'y'
    print(f'Final selection: {sum(len(b) for _, b, _ in files)} bytes · {len(paths) - len(files)} excluded')
    print(f'Recipient: {recipient} · profile: {profile} · checks: {", ".join(checks) or "none"}')
    for name, data, executable in files:
        print(f'{ascii(name)} · {len(data)} bytes' + (' · executable' if executable else '')
              + (' · editable copy' if name in editable else ''))
    question = (f'Use {len(files)} files in the offline copy?' if recipient.startswith('offline-')
                else f'Share {len(files)} files with Dot?')
    if _ask(question + ' [y/N] ') != 'y':
        raise Refused('Sharing cancelled.')
    for name, data, _ in files:
        if read(name) != rows[name][:3]:
            raise Refused('File replaced after preview; review again.')
        policy.scan_file(name, data)
    if remember:
        _save(project, added)
    return Snapshot(recipient, profile, checks, editable, tuple(files))


def review_snapshot(root, paths, *, required=(), profile='read-only', recipient='Dot', checks=(), editable=()):
    """Return the immutable bytes to use, not a licence to reopen the project."""
    try:
        root, project = _project(root)
        return _review(project, _names(paths), lambda name: policy.read_member(root, name), required,
                       profile, recipient, checks, editable)
    except Refused:
        raise
    except (Exception, KeyboardInterrupt):
        raise Refused('Incomplete workspace review; nothing authorized.') from None


def review(root, paths, *, required=(), profile='read-only'):
    """Path-only compatibility API. Caller must already hold the same immutable snapshot."""
    return review_snapshot(root, paths, required=required, profile=profile).paths


def review_blobs(root, blobs, *, required=(), profile='read-only', recipient='Dot', checks=(), editable=()):
    """Git handoff: review the exact regular blobs, never their working-tree counterparts."""
    try:
        project = _project(root)[1]
        entries = tuple(islice(blobs, _MAX_FILES + 1))
        paths = _names(n for n, _, _ in entries)
        table = {}
        for name, (_, data, mode) in zip(paths, entries, strict=True):
            if type(data) is not bytes or type(mode) is not bool:
                raise Refused('Invalid snapshot member.')
            table[name] = data, mode, None
        return _review(project, paths, table.__getitem__, required, profile, recipient, checks, editable)
    except Refused:
        raise
    except (Exception, KeyboardInterrupt):
        raise Refused('Incomplete workspace review; nothing authorized.') from None
