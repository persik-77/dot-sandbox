"""Fixed commands only. No shell, ambient environment, inherited repo or project config."""
import json
import os
from pathlib import Path
import select
import subprocess as sp
import sys
import tempfile
import time

import policy


def bounded(argv, cwd, stdin, env, limit, cancelled):
    deadline = time.monotonic() + 4
    output = bytearray()
    with sp.Popen(argv, cwd=cwd, stdin=stdin, stdout=sp.PIPE, stderr=sp.STDOUT,
                  env=env, close_fds=True, start_new_session=True) as proc:
        try:
            assert proc.stdout is not None
            while not cancelled() and time.monotonic() < deadline:
                if select.select([proc.stdout], [], [], 0.04)[0]:
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        if proc.poll() is not None:
                            return proc.returncode, bytes(output)
                        time.sleep(0.01)
                    output.extend(chunk)
                    if len(output) > limit:
                        raise ValueError('Output budget')
            raise TimeoutError
        finally:
            if proc.poll() is None:
                proc.kill()


def run_check(state, files, check, cancelled):
    source = {p: text for p, text in files.items() if p.endswith('.py')}
    if (check not in ('unittest', 'compile') or not source or
            (check == 'unittest' and any(not p[:-3].isidentifier() for p in source))):
        raise ValueError('Unsupported check')
    worker = Path(__file__).resolve().with_name('worker.py')
    with tempfile.TemporaryDirectory(dir=state) as folder, tempfile.TemporaryFile(dir=folder) as data:
        data.write(json.dumps([check, source]).encode())
        data.seek(0)
        code, output = bounded([sys.executable, '-ISBu', str(worker), str(os.getpid())], folder, data,
                               {'LC_ALL': 'C.UTF-8'}, 16384, cancelled)
    if code == 42 and (b'Ran ' if check == 'unittest' else b'Compiled ') in output:
        code = 0
    elif code != 1:
        raise ValueError('Unavailable or interrupted')
    policy.scan(output)
    return dict(check=check, exit_code=code, output=output.decode())


def git_diff(state, baseline, files, cancelled):
    with tempfile.TemporaryDirectory(dir=state) as folder:
        for side, tree in (('a', baseline), ('b', files)):
            for path, text in tree.items():
                dst = Path(folder, side, path)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(text.encode())
        env = dict(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_ATTR_NOSYSTEM='1', GIT_CEILING_DIRECTORIES=str(state),
                   HOME=folder, LC_ALL='C')
        argv = ['/usr/bin/git', 'diff', '--no-index', '--no-prefix', '--no-renames',
                '--no-ext-diff', '--no-textconv', '--no-color', '--', 'a', 'b']
        code, output = bounded(argv, folder, sp.DEVNULL, env, 65536, cancelled)
    if code != int(files != baseline) or bool(output) != bool(code):
        raise ValueError('Missing diff')
    policy.patch_scan(output)
    return output.decode()
