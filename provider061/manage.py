import os,sys,stat,secrets,asyncio,fcntl,json,subprocess,shutil,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from aiohttp import web
from transport import Browser,Desktop
from server import app,MODELS

ROOT=Path(os.environ.get('DOT_HOME',Path.home()/'.local/share/dot061')).absolute()
port=int(os.environ.get('DOT_PORT','18861'));url=f'http://127.0.0.1:{port}/v1'

def atomic(file,value):
    fd,name=tempfile.mkstemp(dir=file.parent)
    with os.fdopen(fd,'w') as f:f.write(value)
    if file.suffix=='.json':json.loads(Path(name).read_text())
    os.replace(name,file)

def setup():
    key=ROOT/'key'
    if not key.exists():
        with key.open('x') as f:f.write(secrets.token_hex(32))
    if key.is_symlink() or key.stat().st_mode&0o077:raise SystemExit('private key required')
    names={m:m.split('-')[0].title()+' 6.2 '+m.split('-')[-1].title().replace('Xhigh','XHigh') for m in MODELS}
    config={'name':'Dot','base_url':url,'key_env':'DOT_LOCAL_API_KEY','extra_headers':{'X-Dot-Binding':'${DOT_CHAT_BINDING}'},'transport':'chat_completions','default_model':next(iter(names)),'models':{k:{'name':v,'supports_tools':True} for k,v in names.items()}}
    oc={'$schema':'https://opencode.ai/config.json','enabled_providers':['dot-local'],'provider':{'dot-local':{'npm':'@ai-sdk/openai-compatible','name':'Dot','options':{'headers':{'X-Dot-Binding':'{env:DOT_CHAT_BINDING}'},'baseURL':url,'apiKey':'{env:DOT_LOCAL_API_KEY}'},'models':{k:{'name':v} for k,v in names.items()}}},'model':'dot-local/'+next(iter(names))}
    home=ROOT/'hermes';home.mkdir(exist_ok=True)
    atomic(home/'config.yaml',json.dumps({'providers':{'dot-local':config},'model':{'provider':'custom:dot-local','default':next(iter(names))}},indent=2))
    atomic(ROOT/'opencode.json',json.dumps(oc,indent=2));print('Dot Local',url,ROOT,flush=True)

async def start(driver):
    if isinstance(driver,Browser):await driver.start(ROOT)
    api=app(ROOT,(ROOT/'key').read_text().strip(),driver)
    if isinstance(driver,Browser):
        async def shutdown(_):await driver.context.close();await driver.driver.stop()
        api.on_cleanup.append(shutdown)
    return api

def main(cmd,*args):
    os.umask(0o077);ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid!=os.getuid() or ROOT.stat().st_mode&0o077:raise SystemExit('private DOT_HOME required')
    marker=ROOT/'owner'
    guard=os.open(ROOT,os.O_DIRECTORY|os.O_RDONLY)
    if cmd=='setup':
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if marker.exists() and marker.read_text()!='dot061':raise SystemExit('not our directory')
        if not marker.exists() and any(ROOT.iterdir()):raise SystemExit('choose empty DOT_HOME')
        atomic(marker,'dot061');setup();return
    if not marker.exists() or marker.read_text()!='dot061':raise SystemExit('run setup first')
    if cmd=='autopilot':
        from repair_task import main as repair
        return repair(ROOT,port,args)
    if cmd in ('hermes','opencode'):
        os.environ.setdefault('DOT_CHAT_BINDING',secrets.token_hex(16))
        os.environ['DOT_LOCAL_API_KEY']=(ROOT/'key').read_text().strip()
        if cmd=='hermes':os.environ['HERMES_HOME']=str(ROOT/'hermes')
        else:
            os.environ['OPENCODE_CONFIG']=str(ROOT/'opencode.json')
            if args[:1]==('run',) and ('--format=json' in args or ('--format','json') in zip(args,args[1:])):
                from oc_tail import run
                raise SystemExit(run(args))
        os.execvp(cmd,[cmd,*args])
    if cmd=='doctor':
        from urllib.request import Request,urlopen
        with urlopen(Request(url+'/models',headers={'Authorization':'Bearer '+(ROOT/'key').read_text().strip()}),timeout=4) as f:print([m['id'] for m in json.load(f)['data']]);return
    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if cmd=='remove':
        backup=ROOT.with_name(ROOT.name+'.disabled-'+secrets.token_hex(4));ROOT.rename(backup);print('Retained private data at',backup);return
    if cmd=='pair':atomic(ROOT/'display',Desktop('').locate());return
    if cmd!='serve':raise SystemExit('setup | pair | serve [--desktop] | doctor | hermes | opencode | remove; stop with Ctrl+C')
    if args==('--accessible',):
        from transport import Accessible
        driver=Accessible((ROOT/'display').read_text())
        driver.guard_fd=guard
    elif args==('--desktop',):driver=Desktop((ROOT/'display').read_text())
    elif not args:driver=Browser()
    else:raise SystemExit('unknown transport')
    web.run_app(start(driver),host='127.0.0.1',port=port,access_log=None)
if __name__=='__main__':main(*sys.argv[1:])