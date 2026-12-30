"""Consent-based local profile management. main(argv) includes the verb."""
import sys
if sys.platform == 'win32':
    from pathlib import Path as _BootPath
    sys.path.insert(0,str(_BootPath(__file__).resolve().parent))
    from ntboot import boot as _ntboot
    _ntboot()
import fcntl
import http.client
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import time

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from host_setup.common import local_package, Problem
if __name__ == '__main__':
    try:
        local_package('provider')
    except Problem as exc:
        raise SystemExit(str(exc)) from None
from provider import provider_api, setup_runtime as runtime
from provider.clients_profiles import NAMES, MODEL, ENV, edit, encode, parse, require

MODELS = provider_api.MODELS


MAX_SIZE = 4 * 1024**2


def _nt_private(path):
    from windows.win_os import private_ok, reject_reparse
    for part in (*reversed(path.parents), path):
        reject_reparse(part)
    return path.is_absolute() and path.resolve(strict=True)==path and private_ok(path)


def secure_dir(path, private=False):
    if os.name=='nt':
        require(_nt_private(path) and stat.S_ISDIR(path.lstat().st_mode))
        return
    info = path.lstat()
    require(path.is_absolute() and path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid() and not info.st_mode & (0o077 if private else 0o022))


def read(path):
    secure_dir(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= MAX_SIZE)
        if os.name=='nt':
            require(_nt_private(path) and os.path.samestat(info,path.lstat()))
        else:
            require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
        raw = f.read(MAX_SIZE+1)
    require(len(raw) <= MAX_SIZE)
    return raw


def replace(path, before, data, mode=0o600):
    secure_dir(path.parent)
    require(len(data) <= MAX_SIZE)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.dot071-')
    tmp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        require(read(tmp) == data)
        if path.suffix == '.json':
            parse(data)
        if before is None:
            require(not os.path.lexists(path))
        else:
            require(read(path) == before)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def safe_profile(home, path):
    require(path.is_relative_to(home) and '..' not in path.parts and str(path).isprintable())
    secure_dir(home)
    for folder in path.relative_to(home).parts[:-1]:
        home = home / folder
        secure_dir(home)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size<=MAX_SIZE)
    require(_nt_private(path) if os.name=='nt' else info.st_uid==os.getuid() and not info.st_mode & 0o022)


def installed(home, folder, pattern):
    base = home / folder
    try:
        secure_dir(base)
        return sorted(base.glob(pattern))
    except (OSError, ValueError):
        return []


def discover(home):
    candidates = [('hermes', home/'.hermes/config.yaml'),
                  ('opencode', home/'.config/opencode/opencode.json'),
                  ('openclaw', home/'.openclaw/openclaw.json')]
    for base in installed(home, '.hermes/profiles', '*'):
        candidates.append(('hermes', base/'config.yaml'))
    for base in installed(home, '.', '.openclaw-*'):
        candidates.append(('openclaw', base/'openclaw.json'))
    for var, name, suffix in [('HERMES_HOME','hermes','config.yaml'),
                              ('XDG_CONFIG_HOME','opencode','opencode/opencode.json'),
                              ('OPENCODE_CONFIG','opencode',''), ('OPENCLAW_CONFIG_PATH','openclaw','')]:
        if os.environ.get(var):
            path = Path(os.environ[var])/suffix
            if path.name == {'hermes':'config.yaml','opencode':'opencode.json','openclaw':'openclaw.json'}[name]:
                candidates.append((name,path))
    extensions = {'continue':[], 'cline':[]}
    for ide in ('.vscode', '.vscode-server', '.vscode-insiders', '.vscode-server-insiders', '.cursor', '.cursor-server'):
        for name, ext in [('continue','continue.continue'),('cline','saoudrizwan.claude-dev')]:
            for path in installed(home, ide+'/extensions', ext+'-*'):
                try:
                    safe_profile(home,path/'package.json')
                except (OSError, ValueError):
                    continue
                extensions[name].append(ide)
    if extensions['continue']:
        directory = home/'.continue'
        cfg = directory/'config.yaml'
        candidates.append(('continue', cfg if os.path.lexists(cfg) else directory/'config.json'))
    found = []
    for name,path in dict.fromkeys(candidates):
        try:
            safe_profile(home,path)
        except (OSError, ValueError):
            continue
        if name == 'opencode' and os.path.lexists(path.with_suffix('.jsonc')):
            continue
        found.append((name,path))
    return found, extensions


class CatalogStatus(int):
    """Keep the numeric status contract for key rotation and older listeners."""
    pairs: dict


def status(port, key, method='GET', path='/v1/models', headers=None):
    # Never use an inherited proxy, follow a redirect or print a response body.
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        from ntboot import user_home
        root = (Path(os.environ['DOT_HOME']) if 'DOT_HOME' in os.environ else user_home()/'.local/share/dot061').absolute()
        runtime.connect_owned(conn,root,port)
        conn.request(method, path, headers={**(headers or {}), 'Authorization':'Bearer '+key})
        response = conn.getresponse()
        if method=='GET' and path=='/v1/models' and response.status==200:
            data = parse(response.read(65537))
            result = CatalogStatus(response.status)
            result.pairs = provider_api.caps.sanitized(data.get('accepted_pairs'))
            return result
        return response.status
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return 0
    finally:
        conn.close()


def confirm(record, key):
    # Only the agent sends a model request. The operator must also see its answer.
    name = record['client'].split('-')[0]
    model = provider_api.caps.select_preset(provider_api.PRESETS,record.get('model',MODEL))
    # Older providers ignore the model header and only recognize DOT071.
    code = ('DOT071-' if model==MODEL else 'DOT072-') + secrets.token_hex(12)
    if name!='cline':
        print(f'Restart the selected client with the current {ENV} and select Dot / {model}.')
    if name == 'hermes':
        print(f'Choose dot-local / {model} without a separate reasoning_effort. '
              'The standard Hermes Thinking menu may replace Ultra with Max.')
        print(f'Browser limit: {provider_api.BROWSER_LIMIT_UTF16} UTF-16 units including instructions and schemas. '
              'Send images as image_url parts, not inline text.')
    if name in ('hermes', 'opencode', 'openclaw'):
        print(f'From the full distribution root: python3 -IB examples/clients/with_key.py {name}')
    elif name == 'continue':
        print(f'Set {ENV} in the local Continue secret store. Do not paste the key into the configuration.')
    print('In a new chat without tools, send: Reply exactly ' + code)
    if input('Press Enter if the reply matches exactly; otherwise type no: ').strip():
        return False
    headers = {'X-Dot-Client':record['client'], 'X-Dot-Check':code}
    if model!=MODEL:
        headers['X-Dot-Check-Model'] = model
    return status(record['port'], key, 'HEAD', '/v1/client-check', headers) == 204


def choose(found):
    for index,(name,path) in enumerate(found,1):
        print(f'{index}. {name}: {path}')
    if len(found)==1:
        return found if input('Apply changes? [y/N] ').strip().lower() in ('y','yes','\u0434','\u0434\u0430') else []
    answer = input('Numbers separated by commas / all / skip [skip]: ').strip().lower()
    if answer in ('all','\u0432\u0441\u0435','\u0432\u0441\u0451'):
        return found
    if answer in ('','skip','\u043f\u0440\u043e\u043f\u0443\u0441\u0442\u0438\u0442\u044c','\u043d\u0435\u0442'):
        return []
    indexes = [int(x) for x in re.split(r'[, ]+',answer)]
    require(all(1 <= i <= len(found) for i in indexes))
    return [v for i,v in enumerate(found,1) if i in indexes]


def manual(port):
    print(f'Chat Completions: http://127.0.0.1:{port}/v1; choose an exact preset from provider models; key from {ENV}.')
    print('X-Dot-Binding: unique chat ID. If unavailable, omit the header.')


def cline_check(root, port, path, remove):
    # Only a local setup note, never an IDE profile or a reusable receipt.
    raw = read(path) if os.path.lexists(path) else None
    previous = parse(raw) if raw is not None else None
    if previous is not None:
        require(set(previous)=={'client','port','model'} and (_nt_private(path) if os.name=='nt' else not path.lstat().st_mode & 0o077)
                and provider_api.CLIENT.fullmatch(previous['client']) and previous['client'].startswith('cline-')
                and type(previous['port']) is int and 1 <= previous['port'] <= 65535
                and (previous['model'] in provider_api.PRESETS or previous['model'] in ('sol-6.2-high','sol-6.2-max','sol-6.2-ultra')))
    yes = ('\u0434\u0430','\u0434','y','yes')
    if remove:
        print('Restore the previous IDE profile. Remove only the separate Dot profile and its secret. '
              'Dot does not verify removal or revoke the shared key.')
        if not previous:
            print('No local Cline record.')
            return True
        if input('Remove the Cline record from DOT_HOME? [y/N] ').strip().lower() not in yes:
            return False
        require(read(path)==raw)
        path.unlink()
        return True
    if previous and previous['port']!=port:
        print('Port changed. Check DOT_PORT or run disconnect --cline first.')
        return False
    default = previous['model'] if previous and previous['model'] in provider_api.PRESETS else MODEL
    default = os.environ.get(provider_api.caps.PRESET_ENV,default)
    require(default in provider_api.PRESETS)
    print('Use only a separate IDE profile on the Dot host with OpenAI Compatible, custom headers and SecretStorage. '
          'Cancel if any requirement is missing. Make one IDE request; Dot saves only the ID, port and preset.')
    print('Offline preset syntax:', ', '.join(MODELS),
          '· For other exact IDs see provider models. Selection requires current catalog membership.')
    choice = input(f'Verify a separate Cline profile? yes = {default}; enter an exact Model ID to confirm that choice [No]: ').strip().lower()
    model = default if choice in yes else choice
    if model not in provider_api.PRESETS:
        return False
    key = provider_api.private_key(root/'key')
    response = status(port,key)
    if response!=200 or model not in provider_api.caps.presets(getattr(response,'pairs',provider_api.EFFORTS)):
        print('Could not verify /v1/models. Run provider doctor.')
        return False
    client = previous['client'] if previous else 'cline-'+secrets.token_hex(12)
    record = dict(client=client,port=port,model=model)
    print('Select the separate profile you created earlier.' if previous else
          'Create a blank IDE profile for Dot. Leave existing settings unchanged.')
    print(f'OpenAI Compatible · Base URL: http://127.0.0.1:{port}/v1 · Model ID: {model}')
    print('Chat Completions, no reasoning_effort override. Enter the API key from DOT_HOME/key only in the secure IDE field.')
    print('Custom headers: X-Dot-Binding: dot-auto; X-Dot-Client: '+client)
    print('Without a unique task ID, use complete signed tool batches and full history; no helper resume.')
    print('If cancelled or unsuccessful, restore the previous settings of the separate profile or delete the new one in the IDE.')
    if not confirm(record,key):
        print('Cline response not confirmed. Do not retry a request with an uncertain outcome.')
        return False
    if previous!=record:
        replace(path,raw,encode(record))
    require(parse(read(path))==record)
    print('Receipt obtained for',model,'· disconnect: provider disconnect --cline')
    return True


class Profiles:
    def __init__(self, root, port, home, state):
        self.root, self.port, self.home = root, port, home
        self.pairs = provider_api.EFFORTS
        self.registry = state/'profiles.json'
        self.cline = state/'cline.json'
        self.raw = read(self.registry) if os.path.lexists(self.registry) else None
        self.records = parse(self.raw) if self.raw is not None else {}
        for path, record in self.records.items():
            require(provider_api.CLIENT.fullmatch(record['client']) and record['client'].split('-')[0] != 'cline'
                    and type(record['port']) is int and 1 <= record['port'] <= 65535
                    and Path(path).is_relative_to(home) and '..' not in Path(path).parts and path.isprintable())

    def registered(self):
        return [(record['client'].split('-')[0], Path(path)) for path,record in self.records.items()]

    def change(self, name, path, remove):
        safe_profile(self.home, path)
        key = None if remove else provider_api.private_key(self.root/'key')
        old = read(path)
        mode = path.stat().st_mode & 0o777
        records = self.records.copy()
        record = records.get(str(path))
        options = dict(include_auto=provider_api.caps.auto_available(self.pairs), catalog073=True,
                       pairs100={name:list(levels) for name,levels in self.pairs.items()})
        if not remove:
            requested = os.environ.get(provider_api.caps.PRESET_ENV,(record or {}).get('model',MODEL))
            options['model'] = provider_api.caps.select_preset(provider_api.caps.presets(self.pairs),requested)
        if record:
            require(record['client'].startswith(name+'-'))
            new = edit(old, path, record, MODELS, remove=True)
            if remove:
                del records[str(path)]
            elif (record.get('catalog073') is True and
                  record.get('model',MODEL)==options['model'] and
                  provider_api.caps.sanitized(record.get('pairs100',provider_api.EFFORTS))==self.pairs):
                require(record['port']==self.port and confirm(record, key) and read(path)==old)
                print(name, 'verified, already registered')
                return
            else:
                # edit(remove=True) above checked the exact managed profile.
                require(record['port']==self.port and read(path)==old)
                record = dict(record,**options)
                new = edit(new,path,record,MODELS)
                records[str(path)] = record
        else:
            require(not remove)
            record = {'client':name+'-'+secrets.token_hex(12), 'port':self.port, **options}
            new = edit(old, path, record, MODELS)
            records[str(path)] = record
        data = encode(records)
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        backup = self.registry.parent/f'{stamp}-{name}-{secrets.token_hex(6)}.bak'
        replace(backup, None, old)
        require(read(backup)==old)
        print('Private backup:', backup)
        replace(path, old, new)
        try:
            require(read(path)==new)
            if not remove:
                require(confirm(record,key))
            require(read(path)==new)
            replace(self.registry, self.raw, data)
        except BaseException:
            try:
                replace(path, new, old, mode)
                require(read(path)==old and path.stat().st_mode & 0o777 == mode)
                print(name, 'rollback verified')
            except Exception:
                print(name, 'rollback not confirmed: compare manually with backup', backup)
            raise
        self.raw, self.records = data, records
        print(name, 'disconnected' if remove else 'response verified')

    def rotate(self):
        old = provider_api.private_key(self.root/'key')
        fresh = secrets.token_hex(32)
        pending = self.root/provider_api.PENDING
        require(status(self.port,old)==200)
        replace(pending, None, fresh.encode())
        try:
            status(self.port, old, 'POST', '/v1/credentials/rotate', {'X-Dot-Rotation':provider_api.proof(fresh)})
        finally:
            if os.path.lexists(pending) and read(pending) == fresh.encode():
                pending.unlink()
        current = provider_api.private_key(self.root/'key')
        new_status, old_status = status(self.port,fresh), status(self.port,old)
        if current != fresh or new_status != 200 or old_status != 401:
            print('Rotation not confirmed. Check the queue, DOT_HOME, DOT_PORT and provider doctor; do not repeat requests.')
            for name,path in self.registered():
                print(name,path,'not verified')
            return 1
        print('New key accepted, old key rejected. Update your environment from DOT_HOME/key and restart clients.')
        if os.path.lexists(self.cline):
            print('Cline not verified: update the secret in the separate IDE profile and run connect --cline.')
        failed = False
        for name,path in self.registered():
            record = self.records[str(path)]
            try:
                safe_profile(self.home, path)
                edit(read(path),path,record,MODELS,remove=True)
                require(self.port==record['port'])
                print(name,path)
                require(confirm(record,current))
                print(name,'new connection verified')
            except (Exception, KeyboardInterrupt):
                failed = True
                print(name,path,'not confirmed; update the key reference, restart and verify using connect --'+name)
        return int(failed)

    def run(self, verb, selected):
        if verb=='rotate-key':
            return self.rotate()
        remove = verb=='disconnect'
        assisted = 'cline' in selected
        if remove:
            found = self.registered()
            if not assisted and os.path.lexists(self.cline):
                print('Cline is not managed automatically. For a separate profile: provider disconnect --cline.')
        else:
            found, extensions = discover(self.home)
            assisted = assisted and bool(extensions['cline'])
            for name, locations in extensions.items():
                if locations and (not selected or name in selected):
                    print(name, 'IDE environment:', ', '.join(sorted(set(locations))))
            if extensions['cline'] and not selected:
                print('Cline: separate IDE profile (SecretStorage); provider connect --cline.')
        remove_all = remove and selected == {'all'}
        if remove_all:
            selected = set()
        found = [(n,p) for n,p in found if not selected or n in selected]
        missing = selected - {n for n,_ in found}
        if assisted:
            if not cline_check(self.root,self.port,self.cline,remove):
                return 1
            missing.discard('cline')
            if selected=={'cline'}:
                return 0
        if missing:
            print('Supported profiles not found:', ', '.join(sorted(missing)))
        if not found:
            if not remove and not assisted:
                manual(self.port)
            elif remove:
                print('No managed connections.')
            return int(bool(missing) and not remove)
        print('Disconnect Dot:' if remove else 'Set up Dot and send one test request from each selected client:')
        chosen = choose(found)
        if remove_all and chosen != found:
            print('Removal cancelled: select all managed connections to proceed.')
            return 1
        if chosen and not remove:
            response=status(self.port,provider_api.private_key(self.root/'key'))
            require(response==200)
            self.pairs=provider_api.caps.sanitized(getattr(response,'pairs',provider_api.EFFORTS))
            catalog=provider_api.caps.presets(self.pairs)
            for _,path in chosen:
                previous = self.records.get(str(path),{}).get('model',MODEL)
                if os.environ.get(provider_api.caps.PRESET_ENV,previous) not in catalog:
                    print('Selected preset unavailable. Check provider models and set',provider_api.caps.PRESET_ENV)
                    return 1
        failed = bool(missing and not remove)
        for name,path in chosen:
            try:
                print('Profile:',name,path)
                self.change(name,path,remove)
            except ModuleNotFoundError:
                print(name,path,'YAML parsing unavailable; use an environment with PyYAML.')
                failed = True
            except Exception:
                print(name,path,'not confirmed: check format, permissions, conflicts and client response.')
                failed = True
        return int(failed)


def main(argv):
    if argv != ['disconnect','--all'] and (not argv or argv[0] not in ('connect','disconnect','rotate-key') or (
            argv[0]=='rotate-key' and len(argv)>1) or any(arg not in ['--'+n for n in NAMES] for arg in argv[1:])):
        print('connect | disconnect [--hermes --opencode --openclaw --cline --continue] | rotate-key')
        return 2
    try:
        from ntboot import user_home
        home = user_home()
        root = Path(os.environ.get('DOT_HOME',home/'.local/share/dot061')).absolute()
        port = int(os.environ.get('DOT_PORT','18861'))
        secure_dir(root,private=True)
        require(1 <= port <= 65535 and read(root/'owner')==b'dot061')
        state = root/'clients'
        if os.name=='nt':
            from windows.win_os import ExclusiveLock, ensure_private_dir
            ensure_private_dir(state)
            lock=state/'profiles.lock'
            if os.path.lexists(lock):
                require(_nt_private(lock) and lock.is_file() and lock.lstat().st_nlink==1)
            with ExclusiveLock(lock):
                return Profiles(root,port,home,state).run(argv[0],{arg[2:] for arg in argv[1:]})
        state.mkdir(mode=0o700,exist_ok=True)
        secure_dir(state,private=True)
        fd = os.open(state,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return Profiles(root,port,home,state).run(argv[0],{arg[2:] for arg in argv[1:]})
        finally:
            os.close(fd)
    except (Exception, KeyboardInterrupt):
        print('Stopped: check private DOT_HOME, provider status, versions and profile selection.')
        return 1


if __name__ == '__main__':
    from provider.setup import interactive
    if not interactive() or not os.getuid() or os.getuid() != os.geteuid():
        raise SystemExit('Use the owner’s foreground terminal without sudo.')
    raise SystemExit(main(sys.argv[1:]))
