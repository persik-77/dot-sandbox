"""Interactive installer for a verified full source tree. No unattended changes."""
import os, platform, shutil, subprocess as sp, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
OPTIONS = ('provider','sandbox','autopilot','full')

def components(selection):
    parts = set(selection.split(',')) if selection != 'full' else set(OPTIONS[:3])
    if not parts or parts.difference(OPTIONS[:3]):
        raise SystemExit('Choose provider,sandbox,autopilot or full')
    return parts

def plan(host, parts):
    if host not in ('Linux','Darwin','Windows'):
        raise SystemExit('Unsupported OS')
    steps = []
    if parts - {'provider'}:
        if host == 'Linux':
            steps.append('Sandbox: install missing Docker if needed, setup --build --smoke')
        else:
            steps.append(('Lima' if host=='Darwin' else 'WSL2')+' + dedicated Linux VM (~10 GB), Docker and image')
        if 'autopilot' in parts:
            steps.append('Check Autopilot queue (no job started)')
    if 'provider' in parts:
        steps.append('Native Provider: dependencies, browser sign-in, local API and models')
    return steps

def run(*args):
    sp.run(args, cwd=ROOT, check=True)

def confirm(question):
    if input(question+' [y/N] ').strip().lower() not in ('y','yes'):
        raise SystemExit('Cancelled')

def main():
    if len(sys.argv)==4 and sys.argv[1]=='--plan':
        print(*plan(sys.argv[2],components(sys.argv[3])),sep='\n'); return
    if len(sys.argv)!=1:
        raise SystemExit('Usage: launch.py [--plan OS COMPONENTS]')
    host=platform.system()
    print('1 Provider   2 Sandbox   3 Autopilot   4 Full   5 Custom')
    n=input('Choose: ').strip()
    if n=='5':
        choice=input('Comma-separated (provider,sandbox,autopilot): ').lower().replace(' ','')
    elif n in ('1','2','3','4'):
        choice=OPTIONS[int(n)-1]
    else:
        raise SystemExit('Cancelled')
    parts=components(choice)
    print(*plan(host,parts),sep='\n')
    confirm('Proceed with these changes?')
    if sys.version_info < (3,11): raise SystemExit('Python 3.11+ required')
    win=host=='Windows'
    if host=='Darwin' and platform.machine()!='arm64': raise SystemExit('Use Apple Silicon')
    if not win and not os.getuid(): raise SystemExit('Launch as a regular user')
    cli=[sys.executable,'-I','-B',str(ROOT/'windows/cli.py')] if win else ['./dot-sandbox']
    if parts-{'provider'}:
        if host=='Linux':
            flags=[]
            if not shutil.which('docker'):
                confirm('Install git, python3 and docker.io via apt (sudo)?')
                flags=['--install']
            if not flags and sp.run([*cli,'setup','--check'],cwd=ROOT).returncode == 0:
                print('Keeping the existing Docker image.')
            else:
                confirm('Build the local Docker image? This may replace its existing tag.')
                run(*cli,'setup',*flags,'--build')
            confirm('Run the bundled local smoke test via sudo?')
            run(*cli,'setup','--smoke')
        else:
            if win:
                wsl=str(Path(os.environ['SystemRoot'])/'System32/wsl.exe')
                if not Path(wsl).exists(): raise SystemExit('Install WSL from Microsoft and reopen setup')
                if sp.run([wsl,'--version']).returncode:
                    confirm('Install WSL without a distribution? Administrator approval may be required.')
                    run(wsl,'--install','--no-distribution')
                    raise SystemExit('Restart Windows if requested, then reopen setup')
            elif not shutil.which('limactl'):
                if not shutil.which('brew'): raise SystemExit('Install Homebrew from https://brew.sh first')
                confirm('Install Lima using Homebrew?')
                run('brew','install','lima')
            # The VM CLI uses exit 2 specifically for the read-only plan.
            preview=sp.run([*cli,'vm','setup'],cwd=ROOT)
            if preview.returncode != 2:
                raise SystemExit('Unable to verify VM setup plan')
            confirm('Provision this VM?')
            run(*cli,'vm','setup','--yes'); run(*cli,'vm','status')
        if 'autopilot' in parts:
            run(*cli,*([] if host=='Linux' else ['vm']),'autopilot','status')
    if 'provider' in parts:
        if win:
            sys.path.insert(0,str(ROOT))
            from windows.cli import win_root, provider
            home=Path(os.environ.get('DOT_WIN_ROOT') or Path(os.environ['LOCALAPPDATA'])/'DotSandbox')
            fresh=not (home/'provider'/'key').exists()
            run(str(Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'),'-NoProfile','-File',str(ROOT/'windows/Install-DotSandbox.ps1'))
            home=win_root()
            cli[0]=str(home/'venv'/'Scripts'/'python.exe')
            run(*cli,'provider','status')
            instance=provider.load_instance(home/'provider')
            print('Endpoint: http://127.0.0.1:%d/v1' % int(instance['port']))
            if fresh and sys.stdin.isatty() and sys.stdout.isatty() and input('Show new API key here? [y/N] ').lower()=='y':
                print('API key:',provider.checked_key(home/'provider'))
        else:
            if host=='Darwin': run('sh','./install-macos.sh')
            run(*cli,'provider','up')
        run(*cli,'provider','models')
    print('Selected checks completed.')

if __name__=='__main__':
    try: main()
    except (OSError,sp.CalledProcessError,EOFError,KeyboardInterrupt) as exc:
        raise SystemExit('Setup incomplete: '+str(exc))
