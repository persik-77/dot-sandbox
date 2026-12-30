"""Start a trusted installed CLI with its normal profile and current key in env."""
from importlib import import_module
import os
from pathlib import Path
import sys


def main(argv):
    if not argv or argv[0] not in ('hermes','opencode','openclaw'):
        raise SystemExit('with_key.py hermes | opencode | openclaw [client options]')
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'provider'))
    ntboot = import_module('ntboot')
    ntboot.boot()
    private_key = import_module('provider_api').private_key
    root = Path(os.environ['DOT_HOME'] if 'DOT_HOME' in os.environ else ntboot.user_home()/'.local/share/dot061').absolute()
    if os.name=='nt':
        from windows.win_os import private_ok
        if root.resolve(strict=True)!=root or not private_ok(root):raise SystemExit('Private DOT_HOME required')
    elif (root.resolve(strict=True)!=root or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077):
        raise SystemExit('Private DOT_HOME required')
    env = dict(os.environ,DOT_LOCAL_API_KEY=private_key(root/'key'))
    os.execvpe(argv[0],argv,env)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception:
        raise SystemExit('Check DOT_HOME, key permissions and client installation.') from None
