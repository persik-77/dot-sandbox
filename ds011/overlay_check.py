"""Check wiring patches against an owner checkout without changing it."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = Path.home() / 'repos/ds0110/layers/index.json'
PURPOSES = {
    ('provider061/server.py', 'import api071'): 'Wire the Provider API modules and transport dependencies.',
    ('provider061/server.py', 'err'): 'Keep Provider error codes and retry headers consistent.',
    ('provider061/server.py', 'effort'): 'Select only the supported Provider effort presets.',
    ('provider061/server.py', 'compact'): 'Compact routed conversation context before transport.',
    ('provider061/server.py', 'browser_prompt'): 'Keep browser-side transport instructions bounded and explicit.',
    ('provider061/server.py', 'decode'): 'Decode terminal transport messages into the Provider response.',
    ('provider061/server.py', 'turn_slot'): 'Serialize the physical transport turn and retain its lock.',
    ('provider061/server.py', 'prepare'): 'Reject unsupported response parameters before queueing.',
    ('provider061/server.py', 'chat'): 'Drain submitted turns after disconnect and scope unknown delivery.',
    ('provider061/server.py', 'delivery'): 'Keep one tagged transport read alive through detached delivery.',
    ('provider061/server.py', 'dispatch'): 'Keep the turn lock until the same transport turn is terminal.',
    ('provider061/server.py', 'app'): 'Validate, enqueue and deliver requests with scoped recovery and opt-in memory.',
    ('provider061/server.py', 'Stream'): 'Suppress writes to closed clients and tag detached delivery.',
    ('provider061/server.py', 'write'): 'Stop streaming writes after a client disconnect.',
    ('provider061/server.py', 'finish'): 'Avoid finishing an SSE stream on a closed client.',
    ('provider061/server.py', 'requests'): 'Report and reconcile only the owner-scoped request state.',
    ('provider061/test_api071.py', 'import json'): 'Assert detached completion and cached replay with owner-bound claims.',
    ('provider061/test_api071.py', 'class Driver:'): 'Model explicit submission and terminal state in Provider tests.',
    ('provider061/test_api071.py', 'class Local'): 'Verify submitted disconnect drains to a cached terminal response.',
    ('provider061/test_core070.py', 'import sqlite3'): 'Exercise durable Provider request and recovery state.',
    ('provider061/test_core070.py', 'class Driver:'): 'Mark synthetic transport submission before producing a terminal frame.',
    ('provider061/test_core070.py', 'class Recovery'): 'Keep ambiguous post-click outcomes fenced across restart.',
    ('provider061/test_stream061.py', 'import json'): 'Verify streamed disconnects do not cancel the underlying turn.',
    ('provider061/test_stream061.py', 'class Source:'): 'Model submission and terminal confirmation for detached SSE drains.',
    ('provider061/test_stream061.py', 'class Delivery'): 'Assert terminal drain replay and queued turn isolation.',
    ('tests/test_provider_xh.py', 'class DotBoundary:'): 'Mark synthetic acceptance before exercising owner cancellation.',
    ('provider061/core070_state.py', 'class Ledger:'): 'Store request claims, scoped unknown state and reconciliation.',
    ('provider061/core070_state.py', 'blocked'): 'Fence unknown deliveries to the affected owner scope.',
    ('provider061/core070_state.py', 'blocked_ids'): 'Name request IDs that the owner must reconcile.',
    ('native_mcp074/trusted.py', 'from autopilot.verify46 import _patch'): 'Wire Trusted job validation and owner helpers.',
    ('native_mcp074/trusted.py', 'class Broker:'): 'Add read-only project memory to Trusted task context.',
    ('native_mcp074/trusted.py', '_read_task'): 'Read project memory as data and journal its digest.',
    ('dot-sandbox', 'file'): 'Keep the owner launcher aligned with the wired provider.',
    ('dot-sandbox.cmd', 'file'): 'Keep the Windows command launcher aligned with the wired provider.',
    ('dot-sandbox.ps1', 'file'): 'Keep the Windows PowerShell launcher aligned with the wired provider.',
}
HUNK = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: ?(.*))?$')


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _patch(patch_path):
    lines = patch_path.read_bytes().decode('utf-8').splitlines(keepends=True)
    sections = []
    current = None
    for line in lines:
        if line.startswith('diff --git '):
            if current:
                sections.append(current)
            parts = line.split()
            if (len(parts) != 4 or not parts[2].startswith('a/') or parts[3] != 'b/' + parts[2][2:]
                    or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', parts[3][2:])
                    or any(p.lower() in ('.', '..', '.git') for p in parts[3][2:].split('/'))):
                raise ValueError('expected an in-place wiring diff')
            current = dict(header=[line], hunks=[], path=parts[3][2:])
        elif current is not None and line.startswith('@@ '):
            current['hunks'].append([line])
        elif current is not None:
            if current['hunks']:
                current['hunks'][-1].append(line)
            else:
                current['header'].append(line)
    if current:
        sections.append(current)
    if not sections or len({s['path'] for s in sections}) != len(sections):
        raise ValueError('empty or repeated section')
    for section in sections:
        name = section['path']
        if not section['hunks'] or section['header'][-2:] != [f'--- a/{name}\n', f'+++ b/{name}\n']:
            raise ValueError('unsupported wiring diff')
        for hunk in section['hunks']:
            match = HUNK.match(hunk[0].rstrip('\n'))
            function = match.group(5).strip() if match and match.group(5) else ''
            function = re.sub(r'^(?:async\s+)?def\s+', '', function)
            function = function.split('(', 1)[0]
            section.setdefault('contexts', []).append(function)
    return sections


def _manifest(path):
    result = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        match = re.match(r'^([0-9a-f]{64})\s+(.+)$', line)
        if match:
            result[match.group(2)] = match.group(1)
    return result


def _single(section, hunk):
    return ''.join(section['header'] + hunk)


def _copy_file(target, temp, relative):
    source = target / relative
    if not source.is_file():
        return False
    dest = temp / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    return True


def _run_apply(command, cwd, patch_text):
    result = subprocess.run(command, cwd=cwd, input=patch_text.encode('utf-8'), capture_output=True)
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode('utf-8', errors='replace'),
        result.stderr.decode('utf-8', errors='replace'),
    )


def _old_positions(target_file, hunk):
    try:
        header = HUNK.match(hunk[0].rstrip('\n'))
        lines = target_file.read_bytes().decode('utf-8').split('\n')
    except (OSError, UnicodeError):
        return None, []
    if not header:
        return None, []
    start = int(header.group(1))
    old = [line[1:].rstrip('\n') for line in hunk[1:] if line.startswith((' ', '-'))]
    if not old:
        return start, []
    positions = [i + 1 for i in range(len(lines) - len(old) + 1) if lines[i:i + len(old)] == old]
    return start, positions


def _shift_hunk(hunk, position):
    header = HUNK.match(hunk[0].rstrip('\n'))
    old_start, new_start = int(header.group(1)), int(header.group(3))
    old_count, new_count = header.group(2), header.group(4)
    shifted_new = position + new_start - old_start
    old_range = str(position) if old_count is None else f'{position},{old_count}'
    new_range = str(shifted_new) if new_count is None else f'{shifted_new},{new_count}'
    context = f' {header.group(5)}' if header.group(5) else ''
    return [f'@@ -{old_range} +{new_range} @@{context}\n'] + hunk[1:]


def _check_hunk(target, section, hunk):
    relative = Path(section['path'])
    source = target / relative
    if not source.is_file():
        return 'file_missing'
    patch_text = _single(section, hunk)
    with tempfile.TemporaryDirectory(prefix='ds011-overlay-') as tmp:
        work = Path(tmp)
        if not _copy_file(target, work, relative):
            return 'file_missing'
        check = _run_apply(['git', 'apply', '--check', '-'], work, patch_text)
        offset = False
        if check.returncode:
            start, positions = _old_positions(work / relative, hunk)
            for shifted in positions:
                if shifted == start:
                    continue
                shifted_hunk = _shift_hunk(hunk, shifted)
                shifted_patch = _single(section, shifted_hunk)
                check = _run_apply(['git', 'apply', '--check', '-'], work, shifted_patch)
                if check.returncode:
                    continue
                hunk, patch_text, offset = shifted_hunk, shifted_patch, True
                break
            if not offset:
                return 'conflict'
        applied = _run_apply(['git', 'apply', '-'], work, patch_text)
        if applied.returncode:
            return 'conflict'
        return 'applies_with_offset' if offset else 'applies'


def _layer(path, index_path):
    try:
        data = json.loads(index_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return '00-rc2'
    layers = data.get('layers', [])
    if isinstance(layers, dict):
        for ident, layer in layers.items():
            if path in layer.get('changed', []):
                return ident
    elif isinstance(layers, list):
        for layer in layers:
            if path in layer.get('changed', []):
                return layer.get('id', '00-rc2')
    return '00-rc2'


def _purpose(path, function):
    return PURPOSES.get((path, function), PURPOSES.get((path, 'file'), 'Review this hunk for an overlapping owner change.'))


def conflict_map(patch_path, index_path=LAYERS):
    rows = []
    for section in _patch(patch_path):
        for index, (hunk, function) in enumerate(zip(section['hunks'], section['contexts']), 1):
            rows.append(dict(hunk=index, file=section['path'], layer=_layer(section['path'], index_path),
                             function=function or '(file-level)',
                             purpose=_purpose(section['path'], function)))
    header = '| Hunk | File | Layer | Function | Purpose |\n|---:|---|---|---|---|'
    body = '\n'.join(f"| {row['hunk']} | `{row['file']}` | `{row['layer']}` | "
                     f"`{row['function']}` | {row['purpose']} |" for row in rows)
    return header + ('\n' + body if body else '')


def _whole_check(target, section):
    text = ''.join(section['header'] + [line for hunk in section['hunks'] for line in hunk])
    # Git silently skips paths when invoked from a subdirectory of another repo.
    with tempfile.TemporaryDirectory(prefix='ds011-whole-') as tmp:
        if not _copy_file(target, Path(tmp), section['path']):
            return 'file_missing'
        result = _run_apply(['git', 'apply', '--check', '-'], Path(tmp), text)
    return 'applies' if result.returncode == 0 else 'conflict'


def inspect(target, patch_path, manifest_path):
    manifest = _manifest(manifest_path)
    files = []
    bad = False
    for section in _patch(patch_path):
        relative = section['path']
        target_file = target / relative
        if target_file.resolve() != target.resolve() / relative:
            raise ValueError('symlink in wiring target')
        actual = _sha(target_file) if target_file.is_file() else None
        expected = manifest.get(relative)
        if expected is None:
            raise ValueError(f'manifest has no pre-change hash for {relative}')
        bad |= actual is None
        whole = _whole_check(target, section)
        hunks = []
        for index, (hunk, function) in enumerate(zip(section['hunks'], section['contexts']), 1):
            status = _check_hunk(target, section, hunk)
            hunks.append(dict(number=index, context=function, status=status))
            bad |= status in ('conflict', 'file_missing')
        bad |= whole != 'applies'  # an offset hint cannot make a rejected patch safe
        files.append(dict(path=relative, target_sha256=actual, manifest_sha256=expected,
                          base_hash_match=actual == expected, whole_file=whole, hunks=hunks))
    return dict(files=files), bad


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--patch', type=Path, default=Path('wiring.patch'))
    parser.add_argument('--manifest', type=Path, default=Path('wiring-manifest.txt'))
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--map', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.map:
            text = conflict_map(args.patch.resolve())
            (ROOT / 'CONFLICTS.md').write_text('# Wiring conflict map\n\n' + text + '\n', encoding='utf-8')
            print(text)
            return 0
        if args.target is None:
            parser.error('--target is required unless --map is used')
        target = args.target.resolve(strict=True)
        patch_path, manifest_path = args.patch.resolve(strict=True), args.manifest.resolve(strict=True)
        result, bad = inspect(target, patch_path, manifest_path)
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
              '\n'.join(f"{file['path']}: {file['whole_file']} "
                        f"({', '.join(h['status'] for h in file['hunks'])})" for file in result['files']))
        return 1 if bad else 0
    except (OSError, ValueError, subprocess.SubprocessError) as ex:
        print(str(ex), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())