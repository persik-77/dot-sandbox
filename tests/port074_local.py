"""Local-only test runner. Not imported by the application; never uses a real profile."""
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.argv[1:3] != ['provider', 'serve']:
        raise SystemExit('Expected test provider serve')
    state = Path(os.environ['DOT_HOME']).resolve(strict=True)
    if sys.platform == 'win32':
        if not state.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not state.parent.name.startswith('win074-'):
            raise SystemExit('Expected isolated Windows test state')
        port = int(os.environ['DOT_WIN_TEST_HTTPS_PORT'])
        url = f'http://127.0.0.1:{port}/dots/win074'
    elif sys.platform == 'darwin' and state.parent == Path('/tmp').resolve() and state.name.startswith('mac074-r1-'):
        url = os.environ['DOT_PROVIDER_TEST_PAGE']
    else:
        raise SystemExit('Unexpected test home')
    if not re.fullmatch(r'http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}/(?:thread|dots/win074)', url):
        raise SystemExit('Expected test loopback URL')
    sys.path[:0] = [str(ROOT / 'provider061'), str(ROOT)]
    import binding071
    binding071.test_origin = lambda: url
    if sys.platform == 'win32':
        from windows import cli
        cli.win_root = lambda: state.parent
        return cli.main()
    import manage
    return manage.main('serve')


if __name__ == '__main__':
    raise SystemExit(main())
