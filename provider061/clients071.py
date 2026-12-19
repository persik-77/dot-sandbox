"""Consent-based local profile management. main(argv) includes the verb."""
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

from setup071_common import local_package, Problem
if __name__ == '__main__':
    try:
        local_package('provider061')
    except Problem as exc:
        raise SystemExit(str(exc)) from None
from provider061 import api071, setup071_runtime as runtime
from provider061.clients071_profiles import NAMES, MODEL, ENV, edit, encode, parse, require

MODELS = api071.MODELS


MAX_SIZE = 4 * 1024**2


def secure_dir(path, private=False):
    info = path.lstat()
    require(path.is_absolute() and path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid() and not info.st_mode & (0o077 if private else 0o022))


def read(path):
    secure_dir(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o022 and info.st_size <= MAX_SIZE)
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
    require(info.st_uid == os.getuid() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not info.st_mode & 0o022 and info.st_size <= MAX_SIZE)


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


def status(port, key, method='GET', path='/v1/models', headers=None):
    # Never use an inherited proxy, follow a redirect or print a response body.
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        root = Path(os.environ.get('DOT_HOME',Path.home()/'.local/share/dot061')).absolute()
        runtime.connect_owned(conn,root,port)
        conn.request(method, path, headers={**(headers or {}), 'Authorization':'Bearer '+key})
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        conn.close()


def confirm(record, key):
    # Only the agent sends a model request. The operator must also see its answer.
    code = 'DOT071-' + secrets.token_hex(12)
    print(f'Перезапустите выбранный клиент с актуальным {ENV}, выберите Dot / {MODEL}.')
    name = record['client'].split('-')[0]
    if name in ('hermes', 'opencode', 'openclaw'):
        print(f'Из корня полной поставки: python3 -IB examples/clients071/with_key.py {name}')
    elif name == 'continue':
        print(f'Укажите {ENV} в локальном хранилище секретов Continue. Не вставляйте ключ в конфиг.')
    print('В новом чате без инструментов отправьте: Reply exactly ' + code)
    if input('После получения точного ответа нажмите Enter, иначе введите нет: ').strip():
        return False
    return status(record['port'], key, 'HEAD', '/v1/client-check',
                  {'X-Dot-Client':record['client'], 'X-Dot-Check':code}) == 204


def choose(found):
    for index,(name,path) in enumerate(found,1):
        print(f'{index}. {name}: {path}')
    if len(found)==1:
        return found if input('Применить изменения? [да/Нет] ').strip().lower() in ('y','yes','д','да') else []
    answer = input('Номера через запятую / все / пропустить [пропустить]: ').strip().lower()
    if answer in ('all','все','всё'):
        return found
    if answer in ('','skip','пропустить','нет'):
        return []
    indexes = [int(x) for x in re.split(r'[, ]+',answer)]
    require(all(1 <= i <= len(found) for i in indexes))
    return [v for i,v in enumerate(found,1) if i in indexes]


def manual(port):
    print(f'Chat Completions: http://127.0.0.1:{port}/v1, {MODEL}; ключ из {ENV}.')
    print('X-Dot-Binding: уникальный ID чата; если его нет, оставьте заголовок пустым (не передавайте).')


def cline_check(port, key):
    # There is no supported on-disk SecretStorage editor. Do not silently
    # replace the active model or claim ownership of a user's IDE settings.
    print('Cline: только проверка ручной настройки, без записи в IDE и автоматической ротации.')
    if input('Проверить отдельный профиль Cline? [да/Нет] ').strip().lower() not in ('да','д','y','yes'):
        return False
    client = 'cline-'+secrets.token_hex(12)
    print('В отдельном профиле выберите OpenAI Compatible; не меняйте текущий профиль.')
    print(f'http://127.0.0.1:{port}/v1, {MODEL}, ключ через защищённое хранилище IDE.')
    print('Custom headers: X-Dot-Binding: dot-auto; X-Dot-Client: '+client)
    ok = confirm({'client':client,'port':port},key)
    print('Ответ Cline подтверждён; управление профилем вручную.' if ok else
          'Ответ Cline не подтверждён; удалите созданный профиль через IDE.')
    return ok


class Profiles:
    def __init__(self, root, port, home, state):
        self.root, self.port, self.home = root, port, home
        self.registry = state/'profiles.json'
        self.raw = read(self.registry) if os.path.lexists(self.registry) else None
        self.records = parse(self.raw) if self.raw is not None else {}
        for path, record in self.records.items():
            require(api071.CLIENT.fullmatch(record['client']) and record['client'].split('-')[0] != 'cline'
                    and type(record['port']) is int and 1 <= record['port'] <= 65535
                    and Path(path).is_relative_to(home) and '..' not in Path(path).parts and path.isprintable())

    def registered(self):
        return [(record['client'].split('-')[0], Path(path)) for path,record in self.records.items()]

    def change(self, name, path, remove):
        safe_profile(self.home, path)
        key = None if remove else api071.private_key(self.root/'key')
        old = read(path)
        mode = path.stat().st_mode & 0o777
        records = self.records.copy()
        record = records.get(str(path))
        if record:
            require(record['client'].startswith(name+'-'))
            new = edit(old, path, record, MODELS, remove=True)
            if not remove:
                require(record['port']==self.port and confirm(record, key) and read(path)==old)
                print(name, 'подтверждено, запись уже есть')
                return
            del records[str(path)]
        else:
            require(not remove)
            record = {'client':name+'-'+secrets.token_hex(12), 'port':self.port}
            new = edit(old, path, record, MODELS)
            records[str(path)] = record
        data = encode(records)
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        backup = self.registry.parent/f'{stamp}-{name}-{secrets.token_hex(6)}.bak'
        replace(backup, None, old)
        require(read(backup)==old)
        print('Приватная копия:', backup)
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
                print(name, 'откат проверен')
            except Exception:
                print(name, 'откат не подтверждён: сравните вручную с копией', backup)
            raise
        self.raw, self.records = data, records
        print(name, 'отключено' if remove else 'ответ подтверждён')

    def rotate(self):
        old = api071.private_key(self.root/'key')
        fresh = secrets.token_hex(32)
        pending = self.root/api071.PENDING
        require(status(self.port,old)==200)
        replace(pending, None, fresh.encode())
        try:
            status(self.port, old, 'POST', '/v1/credentials/rotate', {'X-Dot-Rotation':api071.proof(fresh)})
        finally:
            if os.path.lexists(pending) and read(pending) == fresh.encode():
                pending.unlink()
        current = api071.private_key(self.root/'key')
        new_status, old_status = status(self.port,fresh), status(self.port,old)
        if current != fresh or new_status != 200 or old_status != 401:
            print('Ротация не подтверждена. Проверьте очередь, DOT_HOME, DOT_PORT и provider doctor; не повторяйте запросы.')
            for name,path in self.registered():
                print(name,path,'не проверен')
            return 1
        print('Новый ключ принят, старый отклонён. Обновите окружение из DOT_HOME/key и перезапустите клиентов.')
        failed = False
        for name,path in self.registered():
            record = self.records[str(path)]
            try:
                safe_profile(self.home, path)
                edit(read(path),path,record,MODELS,remove=True)
                require(self.port==record['port'])
                print(name,path)
                require(confirm(record,current))
                print(name,'новое подключение проверено')
            except (Exception, KeyboardInterrupt):
                failed = True
                print(name,path,'не подтверждено; обновите ссылку на ключ, перезапустите и проверьте через connect --'+name)
        return int(failed)

    def run(self, verb, selected):
        if verb=='rotate-key':
            return self.rotate()
        remove = verb=='disconnect'
        assisted = False
        if remove:
            found = self.registered()
        else:
            found, extensions = discover(self.home)
            for name, locations in extensions.items():
                if locations and (not selected or name in selected):
                    print(name, 'окружение IDE:', ', '.join(sorted(set(locations))))
            if extensions['cline'] and (not selected or 'cline' in selected):
                print('Cline: только вручную (SecretStorage); см. docs/clients071.md.')
                assisted = 'cline' in selected
        remove_all = remove and selected == {'all'}
        if remove_all:
            selected = set()
        found = [(n,p) for n,p in found if not selected or n in selected]
        missing = selected - {n for n,_ in found}
        if assisted and cline_check(self.port,api071.private_key(self.root/'key')):
            missing.discard('cline')
        if missing:
            print('Не найдены поддерживаемые профили:', ', '.join(sorted(missing)))
        if not found:
            if not remove and not assisted:
                manual(self.port)
            elif remove:
                print('Нет управляемых подключений.')
            return int(bool(missing) and not remove)
        print('Отключение Dot:' if remove else 'Настройка Dot и проверка одним запросом из каждого выбранного клиента:')
        chosen = choose(found)
        if remove_all and chosen != found:
            print('Removal cancelled: select all managed connections to proceed.')
            return 1
        if chosen and not remove:
            require(status(self.port,api071.private_key(self.root/'key'))==200)
        failed = bool(missing and not remove)
        for name,path in chosen:
            try:
                print('Профиль:',name,path)
                self.change(name,path,remove)
            except ModuleNotFoundError:
                print(name,path,'недоступен разбор YAML; используйте окружение с PyYAML.')
                failed = True
            except Exception:
                print(name,path,'не подтверждено: проверьте формат, права, конфликты и ответ клиента.')
                failed = True
        return int(failed)


def main(argv):
    if argv != ['disconnect','--all'] and (not argv or argv[0] not in ('connect','disconnect','rotate-key') or (
            argv[0]=='rotate-key' and len(argv)>1) or any(arg not in ['--'+n for n in NAMES] for arg in argv[1:])):
        print('connect | disconnect [--hermes --opencode --openclaw --cline --continue] | rotate-key')
        return 2
    try:
        home = Path.home()
        root = Path(os.environ.get('DOT_HOME',home/'.local/share/dot061')).absolute()
        port = int(os.environ.get('DOT_PORT','18861'))
        secure_dir(root,private=True)
        require(1 <= port <= 65535 and read(root/'owner')==b'dot061')
        state = root/'clients071'
        state.mkdir(mode=0o700,exist_ok=True)
        secure_dir(state,private=True)
        fd = os.open(state,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return Profiles(root,port,home,state).run(argv[0],{arg[2:] for arg in argv[1:]})
        finally:
            os.close(fd)
    except (Exception, KeyboardInterrupt):
        print('Остановлено: проверьте приватный DOT_HOME, состояние провайдера, версии и выбор профилей.')
        return 1


if __name__ == '__main__':
    from provider061.setup071 import interactive
    if not interactive() or not os.getuid() or os.getuid() != os.geteuid():
        raise SystemExit('Use the owner’s foreground terminal without sudo.')
    raise SystemExit(main(sys.argv[1:]))
