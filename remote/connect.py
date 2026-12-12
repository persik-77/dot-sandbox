"""Local onboarding for OpenAI's official tunnel-client; no account login."""
import fcntl
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess as sp
import sys
import tempfile
import time
import warnings

from core import ARCHES, private
import policy
import sessions

PLATFORM = 'https://platform.openai.com/settings/organization'
CHATGPT = 'https://chatgpt.com/#settings/Connectors'
DOWNLOAD = 'https://github.com/openai/tunnel-client/releases/latest'
RELEASES = 'https://github.com/persik-77/dot-sandbox/releases'
TUNNEL_ID = re.compile(r'tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}')
SAFE_ARG = re.compile(r'[a-zA-Z0-9_./:@-]+')
HEALTH_URL = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/?')


class ConnectError(Exception):
    pass


def private_open(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        os.close(fd)
        raise ConnectError('Expected an owner-only regular config file (mode 600).')
    return fd


def validate(data):
    if not isinstance(data, dict) or set(data) != {'tunnel_id', 'runtime_key'}:
        raise ConnectError('Invalid saved tunnel settings; use connect --reconfigure.')
    tunnel, key = data['tunnel_id'], data['runtime_key']
    if not isinstance(tunnel, str) or not TUNNEL_ID.fullmatch(tunnel):
        raise ConnectError('Invalid tunnel ID. Copy the full ID from Platform tunnel settings.')
    if (not isinstance(key, str) or not re.fullmatch(r'[!-~]{12,512}', key)
            or key.startswith('sk-admin-')):
        raise ConnectError('Enter the Platform runtime key, not an admin key or a ChatGPT credential.')
    return data


def read_settings(path):
    try:
        with os.fdopen(private_open(path, os.O_RDONLY), encoding='utf-8') as f:
            body = f.read(4097)
    except FileNotFoundError:
        return None
    if len(body) > 4096:
        raise ConnectError('Invalid saved settings; use connect --reconfigure.')
    try:
        return validate(json.loads(body))
    except (ValueError, UnicodeError):
        raise ConnectError('Invalid saved settings; use connect --reconfigure.') from None


def write_settings(path, data):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='.connect-', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(validate(data), f)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def prompt_settings():
    if not sys.stdin.isatty():
        raise ConnectError('First setup and --reconfigure require an interactive terminal (SSH with a TTY).')
    print(f'Create or select a tunnel: {PLATFORM}/tunnels\n'
          f'Create a restricted runtime key (Tunnels Read + Use): {PLATFORM}/api-keys', flush=True)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            tunnel = getpass.getpass('Tunnel ID (hidden): ').strip()
            key = getpass.getpass('Platform runtime key (hidden): ').strip()
    except (EOFError, getpass.GetPassWarning):
        raise ConnectError('Could not read hidden input. Open an interactive terminal and try again.') from None
    return validate({'tunnel_id': tunnel, 'runtime_key': key})


def demo_workspace(root, state):
    task = state / 'demo'
    if not task.exists():
        cmd = [sys.executable, '-I', '-B', str(root / 'dot.py'), 'demo', str(task)]
        if os.getuid() != 0:
            if not shutil.which('sudo'):
                raise ConnectError('Initial demo setup needs sudo to set the workspace ownership.')
            print('The first run uses sudo only to create the disposable demo.', flush=True)
            cmd = ['sudo', '--', *cmd, '--operator-gid', str(os.getgid())]
        if sp.run(cmd, check=False, timeout=90).returncode:
            raise ConnectError('Could not create the disposable demo.')
    # Never use an existing unrelated directory as an input to the connector.
    work = task / 'workspace'
    if (task.is_symlink() or work.is_symlink() or not work.is_dir() or task.stat().st_uid != 0
            or task.stat().st_mode & 0o022 or work.stat().st_uid != 65532):
        raise ConnectError('The saved demo directory is not a protected Dot Sandbox workspace.')
    return work


def subprocess_env(data):
    # Drop user overrides (raw HTTP logging, upstream origin, additional proxy targets, etc.).
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'LANG', 'LC_ALL', 'DOCKER_HOST', 'DOCKER_CONTEXT') if k in os.environ}
    env['CONTROL_PLANE_API_KEY'] = data['runtime_key']
    return env


def quiet_call(args, env, message):
    if sp.run(args, env=env, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL,
              timeout=35, check=False).returncode:
        raise ConnectError(message)


def ready(port):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        connection.request('GET', '/health/control-plane')
        with connection.getresponse() as r:
            if r.status != 200:
                return False
            state = json.loads(r.read(16385))
        if not isinstance(state, dict) or state.get('component') != 'control-plane':
            return False
        details = state.get('details')
        if not isinstance(details, dict):
            return False
        if details.get('http_status') in (401, 403, 404):
            raise ConnectError('OpenAI rejected the runtime key or tunnel. Check Tunnels Read + Use, '
                               'the tunnel ID and workspace, then use connect --reconfigure.')
        if state.get('status') != 'ok' or not details.get('last_success') or details.get('consecutive_failures') != 0:
            return False
        connection.request('GET', '/readyz')
        with connection.getresponse() as r:
            return r.status == 200 and r.read(128).strip() == b'ready'
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def wait_ready(process, url_file, *, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ConnectError('tunnel-client exited before it became ready. Check the client version and tunnel permissions.')
        if url_file.exists():
            match = HEALTH_URL.fullmatch(url_file.read_text().strip())
            if not match or int(match[1]) > 65535:
                raise ConnectError('Unexpected health listener; refusing to connect outside loopback.')
            if ready(int(match[1])):
                return
        time.sleep(.25)
    raise ConnectError('No successful OpenAI poll and readiness response. Check VPS connectivity, the runtime key and tunnel permissions.')


def remove_session_containers(label, env):
    selector = f'label=io.dot-sandbox.session={label}'
    base = ['docker', 'ps', '-aq', '--no-trunc', '--filter', selector]
    try:
        running = sp.check_output(base, env=env, text=True, timeout=8).split()
        if any(not re.fullmatch(r'[a-f0-9]{64}', cid) for cid in running):
            raise ConnectError('Docker returned an invalid session container ID.')
        if running:
            # A container can auto-remove concurrently with docker rm. Check the
            # label again instead of treating that race as a cleanup failure.
            sp.run(['docker', 'rm', '-f', *running], env=env, stdout=sp.DEVNULL,
                   stderr=sp.DEVNULL, timeout=12, check=False)
            if sp.check_output(base, env=env, text=True, timeout=8).strip():
                raise ConnectError('Could not remove the stopped tunnel session containers.')
    except (OSError, sp.SubprocessError):
        raise ConnectError('Could not verify session container cleanup; check Docker.') from None


def session(client, root, work, image, data, state, *, persist, demo, review_profile=None):
    env = subprocess_env(data)
    # The official CLI splits the command string. Reject punctuation that would change its structure.
    if not all(SAFE_ARG.fullmatch(value) for value in (str(root), str(work), image, str(state), sys.executable)):
        raise ConnectError('Paths and image names used by connect must not contain spaces or shell punctuation.')
    with tempfile.TemporaryDirectory(prefix='run-', dir=state) as d:
        workdir = Path(d)
        label = workdir.name
        target = (f'{sys.executable} -I -B {root}/review.py serve {work}' if review_profile
                  else f'sh {root}/run.sh {work}')
        meter = f'{state}/metrics.json'
        command = (f'env -u CONTROL_PLANE_API_KEY DOT_SANDBOX_IMAGE={image} '
                   f'DOT_SANDBOX_SESSION={label} {sys.executable} -I -B {root}/wire_meter.py {meter} {target}')
        profile = ['--profile', 'dot-sandbox', '--profile-dir', d]
        sessions.journal(state, label, workdir)
        try:
            (state/'probe.json').unlink(missing_ok=True)
            if not review_profile:
                from connect_guide import create
                create(work,image,state)
            run_tunnel(client, profile, command, workdir, data, env, state, persist, demo, review_profile)
        finally:
            (state/'probe.json').unlink(missing_ok=True)
            sessions.recover(state, lambda label: remove_session_containers(
                label, {k: v for k, v in env.items() if k != 'CONTROL_PLANE_API_KEY'}))


def run_tunnel(client, profile, command, workdir, data, env, state, persist, demo, review_profile):
    quiet_call([client, 'init', '--sample', 'sample_mcp_stdio_local', *profile,
                '--tunnel-id', data['tunnel_id'], '--mcp-command', command, '--health-listen-addr', '127.0.0.1:0'],
               env, 'Could not create a private tunnel-client profile. Install a supported full tunnel-client release.')
    quiet_call([client, 'doctor', *profile], env,
               'The official tunnel-client preflight failed. Check Docker access, the client version and the runtime key.')
    url_file = workdir / 'health.url'
    with sp.Popen([client, 'run', *profile, '--health.listen-addr', '127.0.0.1:0', '--health.url-file', str(url_file),
                   '--control-plane.poll-channel=main', '--control-plane.exit-on-required-upgrade', '--log.level', 'warn'],
                  env=env, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True) as process:
        try:
            sessions.journal(state, workdir.name, workdir, process.pid)
            wait_ready(process, url_file)
            if persist:
                write_settings(state / 'settings.secret', data)
            prompt = ('Read sums.py and quote the return line.' if demo
                      else 'Read TASK.md and summarize the task before editing.')
            if review_profile:
                prompt = 'List the snapshot and read a selected source file; do not edit or execute.'
            print(f'Tunnel ready and OpenAI polling succeeded. Keep this terminal open.\n'
                  f'Open ChatGPT: {CHATGPT}\n'
                  f'Add custom MCP server → Tunnel → {data["tunnel_id"]}\n'
                  f'In a Dot chat with the plugin selected, ask: {prompt}\n'
                  'The ChatGPT tool call is a separate check. Ctrl-C stops this tunnel.', flush=True)
            if not review_profile and (state/'probe.json').exists():
                from core import bounded_read
                path = json.loads(bounded_read(state/'probe.json',1024,private_file=True))['path']
                print(f'[4/5] Select your plugin. Ask Dot: Use read_file on {path} and quote the contents.\n'
                      '[5/5] Waiting for a successful MCP read.',flush=True)
                while process.poll() is None:
                    try:
                        receipt = json.loads(bounded_read(state/'access.json',1024,private_file=True))
                        if receipt == {'path':path}:
                            print('[5/5] Confirmed MCP read through the tunnel.',flush=True)
                            break
                    except FileNotFoundError:
                        pass
                    time.sleep(.5)
            code = process.wait()
            if code:
                raise ConnectError('The tunnel stopped unexpectedly. Run connect to reconnect.')
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except sp.TimeoutExpired:
                    process.kill()
                    process.wait()


def connect(root, image, local_doctor, reconfigure, *, work=None, session_name=None, review_profile=None):
    def interrupted(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        client = shutil.which('tunnel-client')
        if not client:
            raise ConnectError(f'Install the official full tunnel-client and add it to PATH: {DOWNLOAD}')
        home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
        if not home.is_absolute():
            raise ConnectError('XDG_CONFIG_HOME must be absolute.')
        state = home / 'dot-sandbox'
        if state.resolve().is_relative_to(root):
            raise ConnectError('Keep Dot Sandbox settings outside the source checkout.')
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = state.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ConnectError('Dot Sandbox settings directory must be owned by you and mode 700.')
        base = state
        state = sessions.state_for(base, session_name)
        with os.fdopen(private_open(state / 'connect.lock', os.O_RDWR | os.O_CREAT), 'r+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ConnectError('A connect session is already running for this settings directory.') from None
            settings = None if reconfigure else read_settings(state / 'settings.secret')
            host = sp.run(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], stdin=sp.DEVNULL,
                          capture_output=True, text=True, timeout=10).stdout.strip().split('/')
            if len(host) != 2 or host[0] != 'linux' or ARCHES.get(host[1]) is None:
                raise ConnectError('Cannot reach a Linux amd64 or arm64 Docker daemon as this user.')
            sessions.recover(state, lambda label: remove_session_containers(label, subprocess_env_without_key()))
            if sp.run(['docker', 'image', 'inspect', image], stdin=sp.DEVNULL, stdout=sp.DEVNULL,
                      stderr=sp.DEVNULL, timeout=10).returncode:
                raise ConnectError(f'Image is not loaded. Build it from this source checkout or load an independently verified matching bundle.')
            demo = work is None and not review_profile
            print('[1/5] Linux Docker and local image available.',flush=True)
            if demo:
                work = demo_workspace(root, state)
            if review_profile:
                import review
                review.selected_snapshot(review.load_profile(review_profile))
                work = Path(review_profile)
            else:
                policy.workspace(work)
                local_doctor(work, None)
            data = settings or prompt_settings()
            print('[2/5] Workspace preflight passed. [3/5] Checking tunnel and MCP transport.',flush=True)
            try:
                from contextlib import nullcontext
                from storage import workspace_lease
                if not review_profile and not demo and os.getuid()!=0:
                    print('For automatic snapshots start a separate administrator dot observe TASK --operator-uid UID before the relay connects.',flush=True)
                with sessions.tunnel_guard(base, data['tunnel_id'], owner=state), (nullcontext() if review_profile else workspace_lease(work)):
                    session(client, root, work, image, data, state, persist=settings is None,
                            demo=demo, review_profile=review_profile)
            except BlockingIOError:
                raise ConnectError('That tunnel is already active in another local session or the workspace is locked for maintenance.') from None
    except KeyboardInterrupt:
        print('\nTunnel stopped.', flush=True)
        return 130
    except ConnectError as exc:
        print(f'dot-sandbox connect: {exc}', file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f'dot-sandbox connect: {exc}', file=sys.stderr)
        return 1
    except (OSError, sp.SubprocessError) as exc:
        print(f'dot-sandbox connect: {type(exc).__name__}; check the local tools and private settings directory.', file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0
def subprocess_env_without_key():
    return {k: os.environ[k] for k in ('HOME', 'PATH', 'LANG', 'LC_ALL', 'DOCKER_HOST', 'DOCKER_CONTEXT') if k in os.environ}


def connect_review(root, image, name, profile, reconfigure=False):
    return connect(root, image, None, reconfigure, session_name=name, review_profile=profile)
