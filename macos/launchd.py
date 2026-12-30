"""Per-user LaunchAgent plist. Validation only unless the caller opts in."""
import hashlib
import tempfile
import os
from pathlib import Path
import plistlib
import subprocess as sp


def label(home):
    tag = hashlib.sha256(os.fsencode(home)).hexdigest()[:20]
    return 'local.dot.provider.' + tag


def plist_bytes(home, port, python, entry):
    payload = {
        'Label': label(home),
        'ProgramArguments': [str(python), '-IB', str(entry), '--watch'],
        'EnvironmentVariables': {
            'DOT_HOME': str(home),
            'DOT_PORT': str(port),
            'DOT071_PRIVATE_VIEW': 'desktop',
        },
        'RunAtLoad': False,
        'KeepAlive': False,
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def validate(data, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, suffix='.plist', delete=False) as out:
        path = Path(out.name)
        out.write(data)
    checked = sp.run(['/usr/bin/plutil', '-lint', str(path)], capture_output=True, text=True)
    if checked.returncode != 0:
        raise ValueError('LaunchAgent plist failed plutil validation')
    return path


def agents_dir(home_root=None):
    root = Path(home_root) if home_root is not None else Path.home()
    return root / 'Library/LaunchAgents'
