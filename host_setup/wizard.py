"""Full distribution wizards. Existing prepared-task and noninteractive routes stay in dot.py."""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
import stat
import sys
import tempfile
import time
import zipfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
import policy
import review
from host_setup.common import ROOT, Problem, atomic, checked, consent, docker, host, image, local_package, private_bytes


def source(path):
    root = Path(path).expanduser().absolute()
    if not path or not root.is_dir() or root.resolve() != root or root == Path('/'):
        raise Problem('Choose a project folder without symbolic links or .. components.')
    return root


def external(root, *locations):
    for path in locations:
        if path.resolve().is_relative_to(root):
            raise Problem('Use a project separate from state, tools and temporary storage.')


def freeze(root, paths, *, required=(), recipient='ChatGPT-MCP', profile='read-only', editable=(), checks=()):
    """Only the bytes returned by the operator's review can leave this project."""
    from autopilot.workspace_tree import _names
    if not isinstance(paths, (tuple, list)) or not 1 <= len(paths) <= 256:
        raise Problem('Select 1–256 specific source files.')
    external(root, Path(tempfile.gettempdir()))
    try:
        from host_setup import file_review
        approved = file_review.review_snapshot(root, paths, required=required, profile=profile,
                                               recipient=recipient, editable=editable, checks=checks)
        if (not isinstance(approved, file_review.Snapshot) or approved.profile != profile
                or approved.recipient != recipient or approved.editable != tuple(editable)
                or approved.checks != tuple(checks) or not approved.files
                or not (set(required) | set(editable)) <= set(approved.paths) <= set(paths)
                or sum(len(data) for _, data, _ in approved.files) > 4 * 1024**2):
            raise Problem('Unexpected review scope or selection larger than 4 MiB.')
        _names(approved.paths, scope=True)
        for name, data, _ in approved.files:
            policy.scan_file(name, data)
        return tuple(sorted(approved.files))
    except ImportError:
        raise Problem('Install the full build with host_setup/file_review.py before sharing.') from None
    except (ValueError, AttributeError, TypeError):
        raise Problem('Snapshot review refused. Change the selection or task; nothing shared.') from None


def describe(tree):
    for name, body, _ in tree:
        print(json.dumps(name), len(body), 'bytes sha256:', hashlib.sha256(body).hexdigest())


def tunnel_client():
    if shutil.which('tunnel-client'):
        return
    folder = Path.home()/'.local/share/dot-sandbox/tunnel-0.0.23'
    if folder.resolve() != folder:
        raise Problem('Choose a non-symlink private tunnel-client directory.')
    target = folder/'tunnel-client'
    if not target.exists():
        consent(f'Install the official OpenAI full tunnel-client v0.0.23 in {folder} using its HTTPS SHA256SUMS.txt?')
        import updater
        release = 'https://github.com/openai/tunnel-client/releases/download/v0.0.23/'
        name = f'tunnel-client-v0.0.23-linux-{core.ARCHES[platform.machine()]}.zip'
        sums = updater.get(release+'SHA256SUMS.txt', 1048576).decode('ascii')
        digest, = re.findall(r'^([0-9a-f]{64}) [ *](?:\./)?' + re.escape(name) + r'$', sums, re.M)
        data = updater.get(release+name, 128*1024**2)
        if hashlib.sha256(data).hexdigest() != digest:
            raise Problem('Tunnel-client checksum failed. No binary installed.')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            member, = [f for f in archive.infolist() if f.filename == 'tunnel-client']
            if not 0 < member.file_size <= 256*1024**2:
                raise Problem('Unexpected tunnel-client binary size.')
            body = archive.read(member)
        core.private(folder.parent)
        core.private(folder)
        atomic(target, body, 0o700)
    core.private(folder)
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or not os.access(target, os.X_OK):
        raise Problem('Expected the private executable tunnel-client. Check its installation.')
    os.environ['PATH'] = str(folder) + os.pathsep + os.environ.get('PATH', os.defpath)


def publish(base, tree, challenge):
    """Publish approved bytes in the stock Review format, without a second Git checkout."""
    repo, store = base/'copy', base/'store'
    bodies = {n: b for n, b, _ in tree}
    if not bodies or len(bodies) != len(tree) or challenge['path'] in bodies or len(bodies) > 63:
        raise Problem('Review MCP supports up to 63 selected Python, JavaScript/TypeScript, Go or Rust source paths.')
    bodies[challenge['path']] = ('# ' + challenge['answer'] + '\n').encode()
    store.mkdir(mode=0o700)
    ident = secrets.token_hex(16)
    snap = store/ident
    snap.mkdir()
    entries = []
    for name, data in sorted(bodies.items()):
        if not review.safe_path(name, source=True) or len(data) > review.MAX_FILE:
            raise Problem('Review requires eligible Python, JS/TS, Go or Rust source paths up to 512 KiB each.')
        policy.scan_file(name, data)
        file = snap/'files'/name
        file.parent.mkdir(parents=True, exist_ok=True)
        review.write_once(file, data, 0o444)
        entries.append(dict(path=name, bytes=len(data), sha256=review.digest(data)))
    oid = review.snapshot_id(entries)
    manifest = dict(version=1, project=review.digest(os.fsencode(repo)), revision=oid, include=sorted(bodies),
                    missing=[], skipped=[], files=entries, source='selection071')
    core.atomic_json(snap/'manifest.json', manifest)
    (snap/'manifest.json').chmod(0o444)
    for directory, _, _ in os.walk(snap, topdown=False):
        Path(directory).chmod(0o555)
    review.write_once(store/'current', (ident+'\n').encode(), 0o600)
    profile = base/'review.json'
    core.atomic_json(profile, dict(repo=str(repo), store=str(store), include=sorted(bodies), approved_revision=oid))
    config = review.load_profile(profile)
    revision, files = review.arm(review.selected_snapshot(config))
    if revision != oid or {n: b.encode() for n, b in files.items()} != bodies:
        raise Problem('Review snapshot does not match approved bytes.')
    return profile


def await_read(process, state, path, seconds=300):
    deadline = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < deadline:
        try:
            receipt = json.loads(private_bytes(state/'access.json', 1024))
        except FileNotFoundError:
            receipt = None
        if receipt == {'path': path}:
            return
        time.sleep(.25)
    raise Problem('MCP read unconfirmed. Check the tunnel and plugin; rerun connect.')


def load_connector():
    # Use a private import so this per-call adapter never changes the normal
    # connect / prepared-task routes. Keep all lifecycle, credential, lock,
    # health and cleanup handling in remote/connect.py.
    spec = importlib.util.spec_from_file_location('setup071_connect', ROOT/'remote/connect.py')
    if spec is None or spec.loader is None:
        raise Problem('Missing official connector.')
    connector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connector)
    return connector


def stage_runner(directory):
    # run.sh bind-mounts the three review modules into the container as UID
    # 65532. An unpacked private build can be 0600 throughout. Do not chmod
    # the installation, mount the project or grant read access to state.
    for name in ('review.py', 'intelligence.py', 'policy.py', 'run.sh', 'wire_meter.py', 'core.py', 'connect_guide.py'):
        data = core.bounded_read(ROOT/name, 1024**2)
        review.write_once(directory/name, data, 0o444 if name in ('review.py','intelligence.py','policy.py') else 0o400)


def relay(profile, challenge, pinned, session, reconfigure, *, tree):
    connector = load_connector()
    approved = review.load_profile(profile)
    expected = review.arm(review.selected_snapshot(approved))
    bodies = {n: b.decode('utf-8') for n, b, _ in tree}
    if not bodies or challenge['path'] in bodies:
        raise Problem('Invalid selection or conflicting control file.')
    bodies[challenge['path']] = '# '+challenge['answer']+'\n'
    if expected[1] != bodies:
        raise Problem('Published bytes differ from the approved snapshot. Review again.')
    run = connector.run_tunnel
    wait = connector.wait_ready
    proven = False

    def monitored(client, options, command, workdir, data, env, state, persist, demo, review_profile):
        def ready(process, url):
            nonlocal proven
            wait(process, url)
            print('Tunnel: OpenAI polling confirmed. MCP: awaiting verified read.\n'
                  f'In ChatGPT open {connector.CHATGPT} → Add custom MCP server → Connection → Tunnel.\n'
                  f'Select {data["tunnel_id"]}, save it and select that MCP plugin in a Dot chat.\n'
                  f'Ask Dot: Use read_file on {challenge["path"]} and quote the contents.\n'
                  'Ctrl-C stops this session and closes access.', flush=True)
            await_read(process, state, challenge['path'])
            proven = True
            print('MCP: confirmed read_file response from this copy. Ctrl-C to disconnect.', flush=True)

        consent(f'Allow the reviewed read-only snapshot on ChatGPT tunnel {data["tunnel_id"]} '
                f'(session {session or "default"}) now?')
        if (review.load_profile(profile) != approved or review.arm(review.selected_snapshot(approved)) != expected
                or expected[1].get(challenge['path']) != '# '+challenge['answer']+'\n'):
            raise Problem('Snapshot or access challenge changed. Review again.')
        connector.wait_ready = ready
        (state/'access.json').unlink(missing_ok=True)
        core.atomic_json(state/'probe.json', challenge)
        run(client, options, command, workdir, data, env, state, persist, demo, review_profile)

    connector.run_tunnel = monitored
    with tempfile.TemporaryDirectory(prefix='runner-', dir=profile.parent) as tmp:
        runner = Path(tmp)
        stage_runner(runner)
        code = connector.connect_review(runner, pinned, session, profile, reconfigure)
    if code in (0, 130) and proven:
        print('Tunnel stopped. Remove the connector in ChatGPT to revoke the saved selection.')
        return 0
    return code or 1


def connect(args):
    host(Path.home())
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Problem('Open an interactive terminal for the MCP wizard.')
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'dot-sandbox'
    print('Tunnel ID and restricted runtime key: OpenAI Platform → Organization → Tunnels and API keys '
          '(Tunnels Read + Use). This is NOT the local Provider key. Hidden entry; saved settings reused.')
    if args.task is not None:
        from dot import protected_workspace
        root = protected_workspace(args.task)
        print('Prepared task: select source paths for read-only access. No .git, shell or writable mount.')
        folder = str(root)
    else:
        folder = input('Project folder (Enter for the disposable test project): ').strip()
        root = source(folder) if folder else ROOT/'examples/demo'
    external(root, config, Path.home()/'.local/share/dot-sandbox/tunnel-0.0.23')
    names = shlex.split(input('Relative source file paths, space separated: ')) if folder else ['sums.py', 'test_sums.py']
    tree = freeze(root, names, required=names if not folder else (), recipient='ChatGPT-MCP:'+(args.session or 'default'))
    print('Read-only snapshot. No shell, edits or original mount. Docker preflight → tunnel polling → MCP read_file.')
    describe(tree)
    challenge = dict(path='probe_' + secrets.token_hex(12) + '.py', answer=secrets.token_hex(24))
    print('Generated control file:', challenge['path'])
    consent('Approve this snapshot for read-only access from ChatGPT?')
    docker(need_git=False)
    pinned = image('base', args.image or os.environ.get('DOT_SANDBOX_IMAGE'))
    previous = os.environ.get('PATH')
    try:
        tunnel_client()
        with tempfile.TemporaryDirectory(prefix='dot-review-') as name:
            profile = publish(Path(name), tree, challenge)
            return relay(profile, challenge, pinned, args.session, args.reconfigure, tree=tree)
    finally:
        if previous is None:
            os.environ.pop('PATH', None)
        else:
            os.environ['PATH'] = previous


def dispatch(argv):
    local_package('autopilot')
    if argv[:1] == ['connect']:
        class Parser(argparse.ArgumentParser):
            def error(self, message):
                # Never echo an unsupported runtime-key argument.
                raise Problem('Use --session NAME, --image IMAGE or --reconfigure. Enter credentials only at the hidden prompt.')
        parser = Parser(prog='dot-sandbox connect', allow_abbrev=False)
        parser.add_argument('--session', type=core.name)
        parser.add_argument('--reconfigure', action='store_true')
        parser.add_argument('--image')
        parser.add_argument('--task', type=Path, help='review selected source from a protected prepared task')
        return connect(parser.parse_args(argv[1:]))
    if argv == ['autopilot', 'setup']:
        local_package('provider061')
        from autopilot.setup_wizard import setup
        return setup()
    raise Problem('Use connect [--session NAME] [--image IMAGE] [--reconfigure] or autopilot setup.')


def main(argv):
    return checked(dispatch, list(argv))


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
