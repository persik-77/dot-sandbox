"""Owner-operated check. No keys, network or process launches in this script."""
import os
from pathlib import Path
import secrets
import shlex
import stat
import sys
import tempfile


def require(ok):
    if not ok:
        raise ValueError('check failed')


def check_file(path, expected):
    require(path.parent.resolve(strict=True)==path.parent)
    with os.fdopen(os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid())
        require(f.read(128)==(expected+'\n').encode())


def main(args):
    if len(args)!=1 or args[0] not in ('hermes','opencode','cline'):
        raise SystemExit('Usage: host_smoke.py hermes | opencode | cline')
    client = args[0]
    launcher = Path(__file__).resolve().parents[2]/'dot-sandbox'
    folder = Path(tempfile.mkdtemp(prefix='dot072-'+client+'-')).resolve()
    require(str(folder).isprintable() and str(launcher).isprintable())
    print('Disposable folder (remove manually after inspection):',folder)
    print('Use a second private terminal, same ready provider. Stop on uncertainty. Never paste logs or keys.')
    run = f'(cd {shlex.quote(str(folder))} && unset DOT_CHAT_BINDING && '
    dot = shlex.quote(str(launcher))+' provider '
    nonce = secrets.token_hex(8)
    if client=='hermes':
        expected = 'H072-'+nonce
        print(run+dot+'hermes chat --provider custom:dot-thinking -m gpt-6.2-astra)')
        print('Select Thinking High. No tools. Send: Reply exactly '+expected)
        print('Require one Dot submission with model=gpt-6.2-astra reasoning_effort=high.')
    else:
        path = folder/'marker.txt'
        original = ('OC072-' if client=='opencode' else 'CL072-')+nonce
        with path.open('x',encoding='ascii') as f:
            f.write(original+'\n')
        if client=='opencode':
            expected = original
            prompt = 'Use the read tool exactly once on marker.txt. No other actions. Reply exactly with its one line.'
            print(run+'DOT_OPENCODE_DIAGNOSTICS=1 DOT_OPENCODE_RECOVER= '+dot+
                  'opencode run --format json -m dot-local/astra-6.2-high '+shlex.quote(prompt)+')')
            print('Require exit 0, one completed read, one native final text and step_finish stop, no recovery.')
        else:
            expected = 'EDIT072-'+nonce
            print('Cline IDE only: open only this folder in the separate Dot profile. One fresh task, no parallel chats.')
            print('Keep X-Dot-Binding: dot-auto. For this task only add X-Dot-Conversation: '+secrets.token_hex(16))
            print('Remove that header before any other task, including on failure. Approve only read and edit.')
            print('Send: Read marker.txt once. Edit only that file, replacing CL072- with EDIT072-. '
                  'Preserve the suffix and final LF. No shell or other actions. Reply exactly with the new line.')
    require(input('Only after the above checks, enter the exact reply marker (blank aborts): ')==expected)
    if client!='hermes':
        check_file(folder/'marker.txt',expected)
    print('Marker matched. Tool activity and requested effort are operator checks, not attested by this script.')


if __name__=='__main__':
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,EOFError,KeyboardInterrupt):
        raise SystemExit('Unverified. Inspect the original task privately; do not resend.') from None
