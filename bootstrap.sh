#!/bin/sh
# Standalone bootstrap. Distribute this entry point via an authenticated channel.
# Neither this script nor the publisher fingerprint may be trusted merely because
# it was served next to the release. Never run as sudo.
set -eu
umask 077
bootstrap() {
    printf '%s\n' 'Dot Sandbox 0.14.1' 'What would you like to set up?' '' \
        '[1] Dot Provider' '[2] Dot Sandbox + MCP' '[3] Autopilot' '[4] All components' '[5] Check system requirements'
    printf '> '
    IFS= read -r choice
    case "$choice" in 1|2|3|4|5) ;; *) exit 2 ;; esac
    system=$(uname -s); machine=$(uname -m); uid=$(id -u)
    printf 'System: %s %s, uid: %s\n' "$system" "$machine" "$uid"
    df -Pk "$HOME"
    if [ -e "$HOME/.local/share/dot-sandbox/current" ]; then printf '%s\n' 'Previous installation detected'; fi
    py=''
    for exe in python3 python3.14 python3.13 python3.12 python3.11; do
        if command -v "$exe" >/dev/null && "$exe" -IBS -c 'import sys; sys.exit(sys.version_info < (3,11))'; then
            py=$exe; break
        fi
    done
    if [ "$choice" = 5 ]; then
        printf 'Python 3.11+: %s, graphical display: %s\n' "${py:-missing}" "${DISPLAY:-${WAYLAND_DISPLAY:-not set}}"
        for exe in openssl git docker tunnel-client uv google-chrome sudo; do
            command -v "$exe" || printf '%s: not on PATH\n' "$exe"
        done
        [ -w "$HOME" ] || printf '%s\n' 'Home not writable'
        [ "$uid" != 0 ] || printf '%s\n' 'Installation requires a non-root account'
        return 0
    fi
    case "$system:$machine" in Linux:x86_64|Linux:amd64|Linux:aarch64|Linux:arm64) ;; *) printf '%s\n' 'Requires Linux amd64 or arm64.' >&2; exit 1 ;; esac
    [ "$uid" != 0 ] && [ -w "$HOME" ] || { printf '%s\n' 'Run as an ordinary user with a writable home.' >&2; exit 1; }
    need=''
    if [ -z "$py" ]; then need=python3; py=python3; fi
    if ! command -v openssl >/dev/null; then need="$need openssl"; fi
    if [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then need="$need ca-certificates"; fi
    if [ -n "$need" ]; then
        if ! command -v sudo >/dev/null || ! command -v apt-get >/dev/null; then
            printf 'Install missing bootstrap dependencies (%s; Python must be 3.11+), then retry.\n' "$need" >&2; exit 1
        fi
        printf 'Bootstrap dependencies only: sudo apt-get install --no-install-recommends %s. Proceed? [y/N] ' "$need"
        IFS= read -r ok
        case "$ok" in y|Y|yes) sudo -- apt-get install --no-install-recommends $need ;; *) exit 1 ;; esac
    fi
    "$py" -IBS -c 'import sys; sys.exit(sys.version_info < (3,11))' || { printf '%s\n' 'Install Python 3.11+ and retry.' >&2; exit 1; }
    exec "$py" -IBS - "$choice" 3<&0 <<'BOOTSTRAP_PY'
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess as sp
import sys
import tarfile
import tempfile
import urllib.request

VERSION = '0.14.1'
PREFIX = 'dot-sandbox-v' + VERSION
ARCHIVE = PREFIX + '-source.tar.gz'
BASE = 'https://github.com/persik-77/dot-sandbox/releases/download/v' + VERSION + '/'
LIMIT = 128 * 1024**2
# Paths inside the published VERSION archive. Update both together at the next release.
REQUIRED = {'dot-sandbox', 'dot.py', 'VERSION', 'host_setup/wizard.py', 'host_setup/common.py',
            'host_setup/__init__.py',
            'provider/setup.py', 'provider/setup_runtime.py', 'provider/manage.py',
            'provider/server.py', 'provider/requirements.txt', 'autopilot/setup_wizard.py',
            'autopilot/project_runner.py', 'host_setup/file_review.py', 'provider/clients.py',
            'autopilot/commands.py', 'host_setup/mcp_task.py', 'policy.py', 'wire_meter.py',
            'provider/clients_profiles.py', 'provider/provider_api.py', 'provider/provider_display.py',
            'remote/connect.py', 'run.sh', 'Dockerfile', '.dockerignore', 'review.py', 'core.py',
            'intelligence.py', 'connect_guide.py', 'sessions.py', 'storage.py', 'autopilot/job_container.py',
            'autopilot/goal_parser.py', 'autopilot/release.py',
            'provider/core_state.py', 'provider/core_inputs.py', 'provider/transport.py',
            'provider/performance.py', 'examples/demo/sums.py', 'examples/demo/test_sums.py'}


class Stop(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Stop(message)


def yes(prompt):
    return input(prompt + ' [y/N] ').strip().lower() in ('y', 'yes')


class HTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, url):
        require(url.startswith('https://'), 'Unsafe release redirect.')
        return super().redirect_request(req, fp, code, msg, headers, url)


def fetch(name, limit):
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPS()).open(BASE + name, timeout=60) as reply:
        data = reply.read(limit + 1)
    require(0 < len(data) <= limit, 'Release asset missing or oversized.')
    return data


def anchor():
    filename = os.environ.get('TRUSTED_KEY') or input('Independently verified publisher PUBLIC PEM (absolute path; Enter to paste): ').strip()
    if filename:
        path = Path(filename)
        require(path.is_absolute() and path.resolve() == path, 'Use an absolute public key path without symlinks.')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
            info = os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022 and info.st_uid in (0, os.getuid()), 'Unsafe public key file.')
            pem = f.read(16385)
    else:
        print('Paste the complete PUBLIC KEY PEM including delimiters:')
        lines = []
        for _ in range(256):
            lines.append(input())
            if lines[-1] == '-----END PUBLIC KEY-----':
                break
        pem = ('\n'.join(lines) + '\n').encode('ascii')
    pin = os.environ.get('TRUSTED_KEY_SHA256') or input('Publisher PEM file SHA-256 from an independent channel: ').strip()
    verify_pin(pem, pin)
    return pem, pin


def verify_pin(pem, pin):
    require(len(pem) <= 16384 and re.fullmatch(rb'-----BEGIN PUBLIC KEY-----\r?\n[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\r?\n?', pem), 'Expected one public PEM.')
    require(re.fullmatch('[0-9a-f]{64}', pin) and hashlib.sha256(pem).hexdigest() == pin, 'Publisher fingerprint mismatch.')


def verify(work, pem, pin, sums, signature):
    verify_pin(pem, pin)
    (work/'publisher.pem').write_bytes(pem)
    (work/'sums.sig').write_bytes(signature)
    result = sp.run(['openssl', 'dgst', '-sha256', '-verify', str(work/'publisher.pem'),
                     '-signature', str(work/'sums.sig')], input=sums, capture_output=True, timeout=15)
    require(result.returncode == 0, 'Invalid publisher signature on SHA256SUMS.')
    entries = {}
    for line in sums.decode('ascii').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64}) [ *](?:\./)?([a-zA-Z0-9_][a-zA-Z0-9_.+-]*)', line)
        require(match and match[2] not in entries, 'Malformed or ambiguous SHA256SUMS.')
        entries[match[2]] = match[1]
    require(ARCHIVE in entries, 'Full source archive not signed for 0.14.1.')
    return entries[ARCHIVE]


def unpack(work, raw, expected):
    require(hashlib.sha256(raw).hexdigest() == expected, 'Source archive digest mismatch.')
    tree = work/'tree'
    tree.mkdir(mode=0o700)
    seen, files, total = set(), set(), 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
        for item in archive:
            path = PurePosixPath(item.name)
            require(path.parts and path.parts[0] == PREFIX and '..' not in path.parts and str(path) == item.name
                    and '\\' not in item.name and item.name.isprintable() and len(item.name) <= 512
                    # git archive defaults to 0664/0775. Never extract those permissions.
                    and (item.isdir() or item.isreg()) and not item.mode & 0o7002 and path not in seen,
                    'Unsafe, duplicate or wrong-version archive entry.')
            seen.add(path)
            total += item.size
            require(len(seen) <= 20000 and 0 <= item.size <= 32*1024**2 and total <= 512*1024**2, 'Source exceeds size limits.')
            name = path.relative_to(PREFIX)
            dest = tree/name
            if item.isdir():
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            files.add(str(name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as src, dest.open('xb') as out:
                shutil.copyfileobj(src, out)
            dest.chmod(0o700 if item.mode & 0o111 else 0o600)
    # Compatibility with the signed release published before the path migration.
    previous = {'dot-sandbox', 'dot.py', 'VERSION', 'host_setup/wizard.py', 'host_setup/common.py',
            'host_setup/__init__.py',
            'provider061/setup071.py', 'provider061/setup071_runtime.py', 'provider061/manage.py',
            'provider061/server.py', 'provider061/requirements.txt', 'autopilot/setup_wizard.py',
            'autopilot/project_runner.py', 'host_setup/file_review.py', 'provider061/clients071.py',
            'autopilot/commands.py', 'host_setup/mcp_task.py', 'policy.py', 'wire_meter.py',
            'provider061/clients071_profiles.py', 'provider061/api071.py', 'provider061/display071.py',
            'remote/connect.py', 'run.sh', 'Dockerfile', '.dockerignore', 'review.py', 'core.py',
            'intelligence.py', 'connect_guide.py', 'sessions.py', 'storage.py', 'autopilot/job_container.py',
            'autopilot/goal_parser.py', 'autopilot/release.py',
            'provider061/core070_state.py', 'provider061/core070_inputs.py', 'provider061/transport.py',
            'provider061/performance070.py', 'examples/demo/sums.py', 'examples/demo/test_sums.py'}
    require((REQUIRED <= files or (VERSION == '0.14.1' and previous <= files)) and (tree/'VERSION').read_bytes() in (VERSION.encode(), (VERSION+'\n').encode())
            and os.access(tree/'dot-sandbox', os.X_OK), 'Wrong VERSION or incomplete distribution. No installer executed.')
    return tree


def identical(a, b):
    def inventory(tree):
        result = {}
        for path in tree.rglob('*'):
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 32*1024**2, 'Unsafe installed file.')
            result[str(path.relative_to(tree))] = info.st_mode, hashlib.sha256(path.read_bytes()).digest()
        return result
    return b.is_dir() and not b.is_symlink() and inventory(a) == inventory(b)


def install(base, choice):
    pem, pin = anchor()
    with tempfile.TemporaryDirectory(dir=base) as scratch:
        work = Path(scratch)
        print('Verifying publisher, detached signature, full source digest, layout and VERSION…')
        digest = verify(work, pem, pin, fetch('SHA256SUMS', 1048576), fetch('SHA256SUMS.sig', 16384))
        tree = unpack(work, fetch(ARCHIVE, LIMIT), digest)
        dest = base/(PREFIX + '-' + digest)
        if os.path.lexists(dest):
            require(identical(tree, dest), 'Existing release differs from signed source. Preserve it and inspect before continuing.')
        else:
            tree.rename(dest)
        current = base/'current'
        require(not os.path.lexists(current) or current.is_symlink() and re.fullmatch(r'dot-sandbox-v[0-9.]+-[a-f0-9]{64}', os.readlink(current)), 'Unmanaged current path; refusing replacement.')
        journal = base/(dest.name + '-' + choice + '.json')
        require(not journal.is_symlink(), 'Unsafe resume record.')
        done = json.loads(journal.read_text()) if journal.exists() else []
        require(type(done) is list and all(c in ('1','2','3') for c in done), 'Invalid resume record.')
        setup = 'provider/setup.py' if (dest/'provider/setup.py').is_file() else 'provider061/setup071.py'
        actions = {'1': ('Provider', setup, 'up'),
                   '2': ('Sandbox + MCP', 'host_setup/wizard.py', 'connect'),
                   '3': ('Autopilot', 'host_setup/wizard.py', 'autopilot', 'setup')}
        failed = False
        for number in ('132' if choice == '4' else choice):
            title, script, *args = actions[number]
            if number in done:
                print(title, ': completed before interruption (not retested)')
                continue
            if choice == '4' and not yes('Open ' + title + ' wizard now? No = defer; project access and task execution require separate consent.'):
                print(title, ': deferred')
                continue
            result = sp.run([sys.executable, '-IB', str(dest/script), *args], cwd=dest)
            print(title, ':', 'wizard completed' if not result.returncode else 'unfinished; inspect status before retrying')
            if result.returncode:
                failed = True
                continue
            done.append(number)
            pending = work/'journal'
            pending.write_text(json.dumps(done))
            require(json.loads(pending.read_text()) == done, 'Resume record failed validation.')
            os.replace(pending, journal)
        print('Source:', dest, '\nManagement:', dest/'dot-sandbox', 'provider status | connect | autopilot setup | autopilot status')
        print('Provider state:', os.environ.get('DOT_HOME', Path.home()/'.local/share/dot061'))
        print('Tunnel settings:', Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'dot-sandbox')
        print('Autopilot:', os.environ.get('DOT_SANDBOX_AUTOPILOT_ROOT', Path.home()/'.local/state/dot-sandbox'))
        require(not failed, 'Previous active installation preserved. Rerun this bootstrap selection to resume.')
        link = work/'next'
        link.symlink_to(dest.name)
        os.replace(link, current)
        journal.unlink(missing_ok=True)
        print('Active installation:', current)


def main(choice):
    base = Path.home()/'.local/share/dot-sandbox'
    require(os.getuid() == os.geteuid() != 0 and base.is_absolute() and base.resolve() == base, 'Use an ordinary account and a non-symlink home path.')
    ancestor = next(p for p in (base, *base.parents) if p.exists())
    require(shutil.disk_usage(ancestor).free >= 1024**3, 'Free at least 1 GiB before installing.')
    print('Plan: verify the official full source, stage beside previous versions in', base,
          'and open selected wizards. Each privileged step is separate.')
    require(yes('Proceed?'), 'Cancelled.')
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = base.stat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o077, 'Installation directory must be private (0700).')
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install(base, choice)
    finally:
        os.close(fd)


if __name__ == '__main__':
    os.dup2(3, 0)
    os.close(3)
    sys.stdin = open(0, encoding='utf-8', closefd=False)
    try:
        main(sys.argv[1])
    except Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(type(exc).__name__ + ': installation interrupted. Check the release, private paths and last step; rerun to resume.')
BOOTSTRAP_PY
}
if [ -t 0 ]; then bootstrap; else bootstrap </dev/tty; fi