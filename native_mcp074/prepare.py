"""Owner terminal only, never on an MCP pipe. Stage only file_review-reviewed bytes."""
import argparse
import os
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy
from host_setup.file_review import review_snapshot
from native_mcp074.workspace import TEXT, digest, encode, identifier, path_ok, persist, require


def prepare(source, destination, task, recipient, files, editable, checks, with_task, fleet):
    identifier(task)
    identifier(recipient)
    require(destination == destination.resolve() and not destination.is_relative_to(source.resolve())
            and destination.parent.is_dir() and not destination.exists())
    for path in files:
        path_ok(path)
    require(not fleet or (with_task and recipient in ('dot1', 'dot3', 'dot4', 'dot9')))
    profile = 'autopilot' if checks else 'edit' if editable else 'read-only'
    grant = dict(task=task, recipient=recipient, editable=editable, checks=checks)
    print(f'Native private stdio: {task} for {recipient}. List/search/read selected text only; '
          'edits stay in the copy; checks execute selected Python in a restricted process.')
    if with_task:
        prompt = input('Non-sensitive single-line task (allows unverified result return): ')
        require(prompt.strip() and len(prompt.encode()) <= TEXT)
        policy.scan(prompt.encode())
        grant['prompt'] = prompt
        if fleet:
            print('Offline Autopilot v2 handoff; requires matching slot and prompt before launch.')
            grant['fleet'] = True
    snapshot = review_snapshot(source, files, recipient=recipient, profile=profile,
                               editable=editable, checks=checks)
    require(len(snapshot.files) <= 64 and all(len(b) <= TEXT for _, b, _ in snapshot.files))
    grant['files'] = {name: digest(body) for name, body, _ in snapshot.files}
    raw = encode(grant)
    require(len(raw) <= 65536)
    destination.mkdir(mode=0o700)
    work, state = destination / 'project', destination / 'state'
    work.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    for name, data, _ in snapshot.files:
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(data)
    persist(state, task + '.json', raw)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--task', required=True)
    parser.add_argument('--recipient', required=True)
    parser.add_argument('--file', action='append', dest='files', required=True)
    parser.add_argument('--edit', action='append', dest='editable', default=[])
    parser.add_argument('--check', action='append', dest='checks', choices=('compile', 'unittest'), default=[])
    parser.add_argument('--with-task', action='store_true')
    parser.add_argument('--fleet', action='store_true')
    os.umask(0o077)
    try:
        prepare(**vars(parser.parse_args()))
    except (ValueError, EOFError, OSError):
        sys.exit('Native staging refused. Do not launch an incomplete staging directory.')


if __name__ == '__main__':
    main()
