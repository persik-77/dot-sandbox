"""Interactive Provider lifecycle; manage.py remains the only API server."""
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import core
from host_setup.common import Problem, checked, consent, host, local_package, packages, private_bytes
if __name__ == '__main__':
    try:
        local_package('provider')
    except Problem as exc:
        raise SystemExit(str(exc)) from None
from provider import provider_api, provider_boot, clients_profiles, provider_display, setup_runtime as runtime

CLIENTS = ('connect', 'disconnect', 'rotate-key')
DEFAULT = provider_api.caps.DEFAULT
AGENTS = tuple('--' + name for name in clients_profiles.NAMES)
YAML = 'PyYAML==6.0.3'
VIEW_CRYPTO = 'cryptography==51.0.1'


def settings():
    from ntboot import user_home
    home = Path(os.environ['DOT_HOME']) if 'DOT_HOME' in os.environ else user_home()/'.local/share/dot061'
    value = os.environ.get('DOT_PORT', '18861')
    if sys.platform == 'darwin':
        from macos.paths import canonical
        try:
            home = canonical(home)
        except (OSError, ValueError):
            raise Problem('DOT_HOME must be an absolute private directory without symlinks.')
    elif not home.is_absolute() or home == Path('/') or home.resolve() != home:
        raise Problem('DOT_HOME must be an absolute private directory without symlinks.')
    if not re.fullmatch('[1-9][0-9]{0,4}', value) or int(value) > 65535:
        raise Problem('Choose a valid DOT_PORT between 1 and 65535.')
    return home, int(value)


def key(home):
    if os.name == 'nt':
        from windows.win_os import private_ok
        if not home.is_dir() or home.resolve()!=home or not private_ok(home):
            raise Problem('Private DOT_HOME ACL required.')
    elif not home.is_dir() or home.resolve() != home or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        raise Problem('Use your private DOT_HOME (0700).')
    if private_bytes(home/'owner', 32) != b'dot061':
        raise Problem('Not a Provider installation. Check DOT_HOME.')
    value = private_bytes(home/'key', 512).decode('ascii').strip()
    if not re.fullmatch('[!-~]{32,512}', value):
        raise Problem('Invalid Provider key; inspect its private storage.')
    return value


def interactive():
    try:
        return (sys.stdin.isatty() and sys.stdout.isatty() and os.isatty(0) and os.isatty(1)
                and os.path.samestat(os.fstat(0), os.fstat(1))
                and sys.stdout.fileno() == 1 and sys.stdin.fileno() == 0
                and os.tcgetpgrp(1) == os.getpgrp())
    except (OSError, ValueError, AttributeError):
        return False


def request(home, port, payload=None):
    api_key = key(home)
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=300 if payload else 4)
    try:
        try:
            runtime.connect_owned(conn, home, port)
        except ConnectionError:
            raise Problem('Unverified Provider listener for DOT_HOME and DOT_PORT; key withheld.') from None
        headers = {'Authorization': 'Bearer ' + api_key}
        if payload is None:
            conn.request('GET', '/health', headers=headers)
        else:
            headers.update({'Content-Type': 'application/json', 'Idempotency-Key': secrets.token_hex(16)})
            conn.request('POST', '/v1/chat/completions', json.dumps(payload).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise Problem(f'Provider HTTP {response.status}. Inspect status and the Dot chat before retrying.')
        data = response.read(1048577)
        if len(data) > 1048576:
            raise Problem('Oversized Provider response.')
        result = json.loads(data)
        if not isinstance(result, dict):
            raise Problem('Malformed Provider response.')
        return result
    finally:
        conn.close()


def health(home, port):
    data = request(home, port)
    if data.get('server') is not True:
        raise Problem('No Provider health evidence.')
    if data.get('authorized') is False or data.get('last_error') == 'login_required':
        raise Problem('ChatGPT sign-in expired. Run provider login.')
    if data.get('pending_verification') is not False or data.get('core', {}).get('reconciliation_required') is not False:
        raise Problem('Inspect the previous Dot turn and reconcile before continuing. Nothing resent.')
    if data.get('busy') is not False or data.get('ready') is not True or data.get('browser') is not True:
        raise Problem('Browser unavailable or busy. Check the paired Dot tab, drafts and provider doctor.')
    if data.get('authorized') is not True:
        raise Problem('ChatGPT authorization not confirmed. Run provider login.')
    return data


def completion(home, port, model, prompt, *, structured=False):
    payload: dict = dict(model=model, messages=[dict(role='user', content=prompt)], store=False, stream=False)
    if structured:
        payload['response_format'] = {'type': 'json_object'}
    data = request(home, port, payload)
    if data.get('object') != 'chat.completion' or data.get('model') != model:
        raise Problem('Unexpected completion envelope.')
    choice, = data['choices']
    msg = choice['message']
    if choice.get('finish_reason') != 'stop' or msg.get('role') != 'assistant' or not isinstance(msg.get('content'), str):
        raise Problem('Incomplete Provider response.')
    return msg['content'].strip()


def live(home, port, model):
    path = home/'test071.json'
    token = secrets.token_hex(12)
    result = dict(at=int(time.time()), profile=model, outcome='uncertain')
    core.atomic_json(path, result)
    try:
        actual = completion(home, port, model, 'Reply only with the following code, without punctuation: ' + token)
        result['outcome'] = 'passed' if actual == token else 'failed'
        core.atomic_json(path, result)
        if actual != token:
            raise Problem('Live challenge failed: response did not match.')
    except BaseException:
        runtime.note(home, 'test_failed')
        raise
    runtime.note(home, 'test_passed')


def _chrome_present():
    if sys.platform == 'darwin':
        from macos.chrome import executable
        try:
            executable()
            return True
        except FileNotFoundError:
            return False
    return Path('/opt/google/chrome/chrome').is_file()


def display():
    if sys.platform == 'darwin':
        from macos.display import describe
        try:
            return describe(os.environ)
        except RuntimeError as exc:
            raise Problem(str(exc)) from None
    if provider_display.choose_display(os.environ) == 'local':
        return 'local X11'
    where = 'SSH without a usable screen' if os.environ.get('SSH_CONNECTION') else 'No usable desktop'
    raise Problem(where + '. Open a local X11 session with xset and Chrome or configure a dedicated desktop.')


def prepare_display(home):
    if sys.platform == 'darwin':
        return display()
    try:
        return display()
    except Problem:
        required = {'/usr/bin/xvfb-run': 'xvfb', '/usr/bin/xauth': 'xauth',
                    '/usr/bin/xset': 'x11-xserver-utils', '/usr/bin/x11vnc': 'x11vnc',
                    '/usr/share/novnc/vnc.html': 'novnc', '/usr/bin/ssh': 'openssh-client'}
        packages([pkg for path, pkg in required.items() if not Path(path).is_file()])
        if not all(Path(path).is_file() for path in required):
            raise Problem('Private desktop dependencies missing.')
        return 'private Xvfb (temporary HTTPS viewer; SSH fallback)'


def python_for(home):
    path = home/'env071/bin/python'
    if not path.is_file():
        return sys.executable
    key(home)
    for directory in (home/'env071', path.parent):
        info = directory.lstat()
        if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Problem('Refusing an unsafe Provider environment.')
    return str(path)


def extras():
    # Keep the legacy serve environment independent of the interactive viewer.
    return (YAML, VIEW_CRYPTO) if provider_display.choose_display(os.environ) == 'virtual' else (YAML,)


def dependencies(python):
    code = ('from importlib.metadata import version; import pathlib,sys; '
            'pairs=[line.split("==") for line in pathlib.Path(sys.argv[1]).read_text().splitlines() if line]; '
            'pairs.extend(x.split("==") for x in sys.argv[2:]); sys.exit(not all(version(k)==v for k,v in pairs))')
    return not sp.run([python, '-IB', '-c', code, str(HERE/'requirements.txt'), *extras()],
                      stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=15).returncode


def registry(health_data=None):
    if health_data is None:
        return provider_api.MODELS, provider_api.EFFORTS
    core_data = health_data.get('core', {})
    efforts = provider_api.caps.sanitized(core_data.get('requested_profiles'))
    return provider_api.caps.presets(efforts), efforts


def profiles(models, efforts):
    print('Request pairs, not execution attestations. Unconfirmed runtime: UNVERIFIED.')
    for name, levels in efforts.items():
        print(' ', name, ', '.join(levels))
    for name, (model, level) in models.items():
        print(' ', name, '→', model, level)


def prepare(home, port):
    host(home)
    if not interactive():
        raise Problem('Open an interactive terminal for browser sign-in.')
    if home.exists():
        core.private(home)
        if any(home.iterdir()) and (not (home/'owner').exists() or private_bytes(home/'owner', 32) != b'dot061'):
            raise Problem('Choose an empty DOT_HOME or an existing Dot installation.')
    installed = (home/'owner').exists()
    if installed:
        key(home)
    running = runtime.owner(home, port)
    if not running:
        runtime.available(port)
        if home.exists():
            runtime.idle(home)
    print(platform.system(), platform.machine(), 'Python', platform.python_version(), 'uv:', shutil.which('uv') or 'optional',
          'existing listener' if running else prepare_display(home))
    if sys.platform == 'darwin':
        from macos.chrome import executable as chrome_executable
        try:
            chrome = chrome_executable()
        except FileNotFoundError:
            chrome = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    else:
        chrome = Path('/opt/google/chrome/chrome')
    python = python_for(home)
    missing = not dependencies(python)
    print('State:', home, '(preserve)' if installed else '(initialize private key and browser profile)',
          '\nChrome:', 'installed' if chrome.is_file() else 'missing',
          '\nTransport and clients:', 'install pinned dependencies including '+', '.join(extras())+' in env071' if missing else 'present')
    if missing and running:
        raise Problem('Stop this Provider before updating its private dependencies, then run provider up.')
    if not chrome.is_file():
        if sys.platform == 'darwin':
            raise Problem('Chrome Stable not found at the macOS Google Chrome app path.')
        if platform.machine() not in ('x86_64', 'amd64'):
            raise Problem('The stock Chrome channel requires Linux amd64. Use a supported Chrome desktop.')
        if not shutil.which('apt-cache') or sp.run(['apt-cache', 'show', 'google-chrome-stable'],
                                                   capture_output=True, timeout=15).returncode:
            raise Problem('Chrome absent from configured signed repositories. Install Google Chrome Stable from Google, then retry.')
        packages(['google-chrome-stable'])
        if not chrome.is_file():
            raise Problem('Chrome Stable not found at /opt/google/chrome/chrome.')
    if missing or not installed:
        consent('Apply this local plan?')
    core.private(home)
    if not installed:
        # manage.setup requires an empty directory. Build the runtime beside
        # the home first, then move it in only after stock setup succeeds.
        if any(home.iterdir()):
            raise Problem('Use an empty private DOT_HOME.')
    if missing:
        import tempfile
        with tempfile.TemporaryDirectory(dir=home.parent) as tmp:
            env = Path(tmp)/'env071'
            exe = str(env/'bin/python')
            if shutil.which('uv'):
                sp.run(['uv', 'venv', '--python', sys.executable, str(env)], check=True)
                install = ['uv', 'pip', 'install', '--python', exe]
            else:
                try:
                    sp.run([sys.executable, '-IB', '-m', 'venv', str(env)], check=True, capture_output=True)
                except sp.CalledProcessError:
                    packages(['python3-venv'])
                    sp.run([sys.executable, '-IB', '-m', 'venv', str(env)], check=True)
                install = [exe, '-IB', '-m', 'pip', '--isolated', 'install']
            if sp.run([*install, '--require-hashes', '--only-binary=:all:', '-r', str(HERE/'runtime.lock')], capture_output=True).returncode:
                raise Problem('Transport installation failed. Check package index access and Python wheel availability, then retry.')
            if not dependencies(exe):
                raise Problem('Dependency check failed. Verify the supported Python version.')
            if not installed:
                sp.run([exe, '-IB', runtime.SERVE, 'setup'], check=True)
            old = home/('env071.previous-' + secrets.token_hex(5))
            if (home/'env071').exists():
                (home/'env071').rename(old)
            try:
                env.rename(home/'env071')
            except BaseException:
                if old.exists() and not (home/'env071').exists():
                    old.rename(home/'env071')
                raise
            python = python_for(home)
    elif not installed:
        sp.run([python, '-IB', runtime.SERVE, 'setup'], check=True)
    key(home)
    core.private(home/'browser')
    return python, not installed


def last(home):
    try:
        test = json.loads(private_bytes(home/'test071.json', 1024))
        if test['outcome'] in ('passed', 'failed', 'uncertain') and test['profile'] in provider_api.PRESETS:
            return f"{test['profile']} {test['outcome']} at {int(test['at'])} UTC epoch"
    except FileNotFoundError:
        pass
    return 'unknown'


def doctor(home, port):
    # Keep the 0.7.0 JSON interface, including when there is no listener.
    from provider import performance as perf
    result = dict(endpoint=f'http://127.0.0.1:{port}/v1', server=False, ready=False,
                  browser=perf.UNKNOWN, authorized=perf.UNKNOWN, last_error='server_offline',
                  system=platform.system(), architecture=platform.machine(), python=platform.python_version(),
                  uv=bool(shutil.which('uv')), chrome=_chrome_present())
    try:
        result['display'] = display()
    except Problem as exc:
        result['display'] = str(exc)
    if home.exists():
        key(home)
        if runtime.owner(home, port):
            try:
                data = request(home, port)
                models, levels = registry(data)
                report = provider_api.public_health(data, perf, models)
                report['requested_profiles'] = levels
                core_state = data.get('core', {})
                state = core_state.get('discovery')
                report['discovery'] = state if state in ('DISCOVERED','TEMPORARY') else 'UNVERIFIED'
                report['server'] = data.get('server') is True
                report['reconciliation_required'] = core_state.get('reconciliation_required') is not False
                report['ready'] = (all(report.get(k) is True for k in ('server','ready','browser','authorized'))
                                   and all(report.get(k) is False for k in ('pending_verification','busy','reconciliation_required')))
                n = data.get('queue_length')
                report['queue_length'] = n if type(n) is int and 0 <= n < 10**12 else None
                report['queue_source'] = 'turn_queue' if data.get('queue_source') == 'turn_queue' else perf.UNKNOWN
                result.update(report)
            except (OSError, ValueError, Problem, http.client.HTTPException, AttributeError):
                result['last_error'] = 'health_unavailable'
    result['context']=dict(browser_utf16=provider_api.BROWSER_LIMIT_UTF16,
                           native_tokens=None,local_index=os.getenv('DOT_LONG_CONTEXT')=='1')
    result['client_binaries']={name:bool(shutil.which(name)) for name in ('hermes','opencode','openclaw','cline','aider','n8n')}
    if result.get('pending_verification') is True or result.get('reconciliation_required') is True:
        hint='Inspect the pending turn and delivery receipt before sending anything else.'
    elif not result['server']:
        hint='Check provider logs and run provider up if stopped.'
    elif result['browser'] is False:
        hint='Reopen the paired browser profile and its original Dot tab.'
    elif result['authorized'] is False:
        hint='Sign in using provider login and check provider doctor again.'
    elif result.get('busy') is True:
        hint='Wait for the current turn; do not submit a duplicate.'
    elif result['ready']:
        hint='Run provider models to inspect the available presets.'
    else:
        hint='Inspect the paired tab, drafts and provider logs.'
    result['next_step']=hint
    print(json.dumps(result, indent=2))
    return 0 if result['ready'] else 1


def status(home, port):
    print(f'Endpoint http://127.0.0.1:{port}/v1')
    if not home.exists():
        print('Process: absent. Run provider up.')
        return 1
    key(home)
    print('Autostart:', autostart(home, port, python_for(home)))
    print('Last live test:', last(home))
    pid = runtime.owner(home, port)
    if not pid:
        if any(event == 'login_required' for _,event in runtime.history(home)[-2:]):
            print('Sign-in or paired chat required. Run provider login. Nothing resent.')
            return 1
        print('Process: not listening on the configured port; authorization unknown. Run provider up.')
        return 1
    print('Process:', pid, 'background' if runtime.record(home) else 'foreground')
    data = request(home, port)
    for name in ('server', 'browser', 'authorized', 'busy', 'pending_verification'):
        print(name, data.get(name) if type(data.get(name)) is bool else 'unknown')
    if data.get('authorized') is False:
        print('Sign in with provider login.')
        return 1
    return 0


def clients(args):
    home, _ = settings()
    python = python_for(home)
    if python != sys.executable:
        return sp.run([python, '-IB', str(HERE/'clients.py'), *args]).returncode
    try:
        from provider import clients
    except ImportError:
        raise Problem('Client integrations require provider/clients.py from the full distribution.') from None
    result = clients.main(args)
    return result if type(result) is int else 1


def autostart(home, port, python, enable=None):
    if enable and provider_display.choose_display(os.environ) == 'virtual':
        provider_boot.configure(home, port, python, True)
        return 'VPS boot (systemd user)'
    if provider_boot.configure(home, port, python, False if enable is False else None):
        return 'VPS boot (systemd user)'
    return 'desktop sign-in' if runtime.desktop(home, port, enable) else 'manual start'


def run(argv):
    if not argv or argv in (['-h'], ['--help']) or argv[1:] in (['-h'], ['--help']):
        print('provider up [--autostart] [agents] | status | key | models | test | doctor | connect [agents] | '
              'disconnect [agents] | rotate-key | restart | stop | logs | login [--ssh] | autostart on|off | remove\n'
              'Agents: --hermes --opencode --openclaw --continue; connect/disconnect --cline guides a separate IDE profile.\n'
              'Use DOT_PROVIDER_PRESET for a specific advertised preset on up, test or connect.\n'
              'Legacy: setup | pair | serve [--desktop | --accessible] | hermes | opencode | autopilot')
        return 0 if argv else 2
    cmd, *args = argv
    if argv==['context-test']:
        import long_context
        return long_context.diagnostic()
    flags = set(AGENTS) if cmd in ('up','connect','disconnect') else set()
    if cmd == 'up':
        flags.discard('--cline')
        flags.add('--autostart')
    if cmd == 'login':
        flags.add('--ssh')
    if cmd == 'autostart':
        if args not in (['on'], ['off']):
            raise Problem('Use provider autostart on or provider autostart off.')
        flags.update(args)
    if set(args) - flags or len(set(args)) != len(args):
        raise Problem('Unexpected arguments; use provider --help.')
    home, port = settings()
    if os.environ.get('DOT_PROVIDER_TEST') == '1' and cmd in ('up', 'login', 'restart', 'test'):
        raise Problem('Test page injection cannot replace ChatGPT sign-in.')
    if cmd == 'models':
        if home.is_dir() and runtime.owner(home, port):
            data = request(home, port)
            models, levels = registry(data)
            if not levels:
                raise Problem('No model capabilities verified by this listener. Inspect provider doctor.')
            profiles(models, levels)
        else:
            print('Offline compatibility syntax only. Check the authenticated catalog before use.')
            profiles(*registry())
        return 0
    if cmd == 'status':
        return status(home, port)
    if cmd == 'doctor':
        return doctor(home, port)
    if cmd == 'key':
        if not interactive():
            raise Problem('Key display requires the owner’s foreground terminal.')
        print('API key', key(home))
        return 0
    if cmd == 'logs':
        key(home)
        for when, event in runtime.history(home):
            print(when, event)
        return 0
    if cmd == '--watch':
        if not os.getuid():
            raise Problem('Never run the Provider as root.')
        key(home)
        return runtime.watch(home, port, request)
    if cmd not in (*CLIENTS, 'up', 'login', 'test', 'restart', 'stop', 'remove', 'autostart'):
        raise Problem('Unknown provider command.')
    if not os.getuid() or os.getuid() != os.geteuid():
        raise Problem('Run provider commands as an ordinary user.')
    if cmd not in ('up', 'login'):
        key(home)
    if cmd == 'autostart':
        if not interactive():
            raise Problem('Use the owner terminal to change autostart.')
        with core.locked(home/'lifecycle.lock', wait=False):
            print('Autostart:', autostart(home, port, python_for(home), args == ['on']))
        return 0
    if cmd in CLIENTS:
        if not interactive():
            raise Problem('Use an interactive owner terminal for client and key changes.')
        if cmd == 'connect':
            health(home, port)
        return clients(argv)
    if cmd in ('stop', 'remove'):
        retained = home
        from contextlib import ExitStack
        with ExitStack() as stack:
            try:
                stack.enter_context(core.locked(home/'lifecycle.lock', wait=False))
            except BlockingIOError:
                # Only a pending launch may be cancelled concurrently. Do not
                # alter autostart, remove data or stop a replacement generation.
                if cmd != 'stop' or os.name == 'nt':
                    raise Problem('Another Provider operation is active.') from None
                instance = runtime.record(home)
                if instance:
                    try:
                        with core.locked(home/'launch071.lock', wait=False):
                            pass
                    except BlockingIOError:
                        runtime.stop(home, port, expected=instance)
                        print('Stopped. Data retained:', retained)
                        return 0
                raise Problem('Provider is busy. Retry stop or cancel sign-in with Ctrl+C.') from None
            if cmd == 'remove':
                if not interactive():
                    raise Problem('Removal requires an interactive owner terminal.')
                if not runtime.record(home):
                    runtime.idle(home)
                consent(f'Disconnect all managed clients, disable this background Provider and rename {home} '
                        'to a private .disabled-* backup? No personal files will be deleted.')
                result = clients(['disconnect', '--all'])
                if result:
                    return result
                autostart(home, port, python_for(home), False)
            else:
                provider_boot.stop(home, port, python_for(home))
            runtime.stop(home, port)
            if cmd == 'remove':
                retained = runtime.archive(home)
        print('Stopped. Data retained:', retained)
        return 0
    first = False
    python = python_for(home)
    if cmd != 'test':
        python, first = prepare(home, port)
        print('Private state and dependencies checked.')
        with core.locked(home/'lifecycle.lock', wait=False):
            if cmd in ('login', 'restart') and runtime.record(home):
                prepare_display(home)
                runtime.stop(home, port)
            elif cmd in ('login', 'restart') and runtime.owner(home, port):
                raise Problem('Stop the foreground serve before restarting or signing in.')
            if not runtime.owner(home, port):
                with core.locked(home/'launch071.lock', wait=False):
                    runtime.launch(home, port, python, ssh='--ssh' in args)
    data = health(home, port)
    print('Local API and authorization checked.')
    if cmd in ('login', 'restart'):
        return 0
    models, efforts = registry(data)
    try:
        selected = provider_api.caps.select_preset(models,os.environ.get(provider_api.caps.PRESET_ENV,DEFAULT))
    except ValueError as exc:
        raise Problem(str(exc)) from None
    if cmd == 'up':
        consent(f'Send one anonymous code challenge to Dot with {selected} in this dedicated chat?')
        models, efforts = registry(health(home, port))
    with core.locked(home/'test071.lock', wait=False):
        if 'uncertain' in last(home):
            if not interactive():
                raise Problem('Uncertain previous delivery. Inspect Dot and use an interactive terminal.')
            consent('Previous challenge delivery uncertain. Inspect Dot first. Authorize a NEW challenge?')
            models, efforts = registry(health(home, port))
        if selected not in models:
            raise Problem('Selected preset no longer available. Inspect provider models; nothing sent.')
        live(home, port, selected)
    if cmd == 'up':
        with core.locked(home/'lifecycle.lock', wait=False):
            mode = autostart(home, port, python, True if '--autostart' in args else None)
        print('Dot Provider is ready')
        print(f'Endpoint      http://127.0.0.1:{port}/v1')
        print('API key      ', key(home) if first and interactive() else 'hidden (provider key)')
        profiles(models, efforts)
        print('Service      ', 'background' if runtime.record(home) else 'foreground',
              mode)
    print('Live test    ', selected, 'challenge matched; requested profile, underlying model not independently confirmed.')
    if cmd == 'up':
        return clients(['connect', *(arg for arg in args if arg != '--autostart')])
    return 0


def focus():
    """Compatibility hook for older launchers; Browser never steals focus."""


def main(argv):
    previous = {name: os.environ.get(name) for name in ('DOT_HOME', 'DOT_PORT')}
    try:
        def dispatch():
            home, port = settings()
            os.environ.update(DOT_HOME=str(home), DOT_PORT=str(port))
            return run(list(argv))
        result = checked(dispatch)
        if result and argv and argv[0] in ('up', 'login', 'restart', 'test'):
            print('Inspect provider status and provider logs. Do not retry an uncertain turn.', file=sys.stderr)
        return result
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
