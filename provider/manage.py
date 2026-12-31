import sys
if sys.platform == 'win32':
    from pathlib import Path as _BootPath
    sys.path.insert(0,str(_BootPath(__file__).resolve().parent))
    from ntboot import boot as _ntboot
    _ntboot()
import os,sys,stat,secrets,fcntl,json,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
if __name__=='__main__' and sys.argv[1:2]==['pool']:
    from provider_pool import serve
    if len(sys.argv)!=3:raise SystemExit('provider pool PRIVATE_CONFIG')
    serve(sys.argv[2]);raise SystemExit(0)
LEGACY=('setup','pair','serve','hermes','opencode','autopilot','doctor','remove')
if __name__=='__main__' and (not sys.argv[1:] or sys.argv[1] not in LEGACY):
    # New management commands must work before the transport is installed.
    os.execv(sys.executable,[sys.executable,'-IB',str(Path(__file__).with_name('setup.py')),*sys.argv[1:]])
from provider_api import private_key,CHAT_PATHS,AUTO_MODEL,AUTO_LABEL,PRESETS,caps,binding
from clients_profiles import thinking
from aiohttp import web
from transport import Accessible,Browser,Desktop
import performance as perf
from server import app,MODELS

from ntboot import user_home as _user_home
ROOT=(Path(os.environ['DOT_HOME']) if 'DOT_HOME' in os.environ else _user_home()/'.local/share/dot061').absolute()
port=int(os.environ.get('DOT_PORT','18861'));url=f'http://127.0.0.1:{port}/v1'

def atomic(file,value):
    fd,name=tempfile.mkstemp(dir=file.parent)
    with os.fdopen(fd,'w') as f:f.write(value)
    if file.suffix=='.json':json.loads(Path(name).read_text())
    os.replace(name,file)

def hermes_args(args):
    # Hermes 1.0.8 sends reasoning_effort=medium for a custom provider when
    # effort is unset, and clamps ultra to max. A Dot preset already names
    # the effort, so an omitted override must clear the client field.
    # An explicit --reasoning stays unchanged and still conflicts if it
    # does not match the preset.
    args=list(args)
    if args[:1]==['warm']:
        if len(args)!=1 or not sys.stdin.isatty():raise SystemExit('warm requires an interactive terminal and no arguments')
        # One interactive Hermes process. Never give all chats a shared session ID.
        return ['chat','--provider','custom:dot-local','--base-url',f'http://127.0.0.1:{port}/hermes/v1',
                '-m',AUTO_MODEL,'--reasoning','none']
    if any(item=='--reasoning' or item.startswith('--reasoning=') for item in args):
        return args
    model = provider = None
    if '--' in args:return args
    for i, item in enumerate(args):
        if item in ('-m', '--model', '--provider'):
            if i+1 == len(args):return args
            if item == '--provider':provider=args[i+1]
            else:model=args[i+1]
        elif item.startswith(('--model=', '-m=')):model=item.split('=',1)[1]
        elif item.startswith('--provider='):provider=item.split('=',1)[1]
    if args[:1] == ['chat'] and provider in (None, 'custom:dot-local') and model in PRESETS:
        args.extend(['--reasoning','none'])
    return args

def setup(*,pairs=None,preset=None):
    # Offline CLI setup generates compatibility syntax only. A host embedding
    # setup may supply the owned listener's snapshot, never a client override.
    levels=caps.COMPAT if pairs is None else caps.sanitized(pairs)
    catalog=caps.presets(levels)
    if preset is None:preset=os.environ.get(caps.PRESET_ENV,caps.DEFAULT)
    try:preset=caps.select_preset(catalog,preset)
    except ValueError as exc:raise SystemExit(str(exc)) from None
    key=ROOT/'key'
    if not key.exists():
        with key.open('x') as f:f.write(secrets.token_hex(32))
    private_key(key)
    names={m:f'Dot {base} {level}' for m,(base,level) in catalog.items()}
    if caps.auto_available(levels):names[AUTO_MODEL]=AUTO_LABEL
    config={'name':'Dot','base_url':url,'key_env':'DOT_LOCAL_API_KEY','extra_headers':{'X-Dot-Binding':'${DOT_CHAT_BINDING}'},'transport':'chat_completions','default_model':preset,'models':{k:{'name':v,'supports_tools':True} for k,v in names.items()}}
    oc={'$schema':'https://opencode.ai/config.json','enabled_providers':['dot-local'],'provider':{'dot-local':{'npm':'@ai-sdk/openai-compatible','name':'Dot','options':{'headers':{'X-Dot-Binding':'{env:DOT_CHAT_BINDING}'},'baseURL':url,'apiKey':'{env:DOT_LOCAL_API_KEY}'},'models':{k:{'name':v} for k,v in names.items()}}},'model':'dot-local/'+preset}
    from ntboot import private_dir
    home=private_dir(ROOT/'hermes')
    if os.name!='nt' and (home.is_symlink() or home.stat().st_uid!=os.getuid() or home.stat().st_mode&0o077):raise SystemExit('private Hermes directory required')
    providers={'dot-local':config}
    if any(v in ('high','xhigh','max') for values in levels.values() for v in values):
        providers['dot-thinking']=thinking(port,config['extra_headers'],pairs=levels,preset=preset)
    atomic(home/'config.yaml',json.dumps({'providers':providers,'model':{'provider':'custom:dot-local','default':preset}},indent=2))
    atomic(ROOT/'opencode.json',json.dumps(oc,indent=2))

def instrument(api,driver):
    # Append after the server's authentication middleware. Never create a
    # second health route or send a model request as part of a diagnostic.
    driver.provider_profiles=tuple(MODELS)
    @web.middleware
    async def measurements(request,handler):
        if request.path=='/health' and request.method=='GET':
            await perf.refresh(driver)
        if request.path in CHAT_PATHS and request.method=='POST':
            with perf.request_scope(driver):return await handler(request)
        return await handler(request)
    api.middlewares.append(measurements)

def doctor(key, *, verify_peer=False):
    # No proxy, redirects, cookies or unfiltered response bodies/errors.
    from http.client import HTTPConnection,HTTPException
    client=HTTPConnection('127.0.0.1',port,timeout=4)
    result: dict=dict(server=False,ready=False,browser=perf.UNKNOWN,authorized=perf.UNKNOWN,
                last_error='server_offline')
    try:
        if verify_peer:
            from provider.setup_runtime import connect_owned
            connect_owned(client,ROOT,port)
        client.request('GET','/health',headers={'Authorization':'Bearer '+key})
        reply=client.getresponse();result['server']=True
        if reply.status!=200:
            result['last_error']='unauthorized' if reply.status in (401,403) else 'health_unavailable'
            return result
        result['last_error']='invalid_health'
        data=json.loads(reply.read(65537))
        if not isinstance(data,dict) or data.get('server') is not True:return result
        for field in ('ready','browser','authorized','busy','warm','pending_verification','tools','vision','image_transport'):
            value=data.get(field)
            result[field]=value if type(value) is bool else perf.UNKNOWN
        for field,choices in [('transport',('Accessible','Browser','Desktop')),
                              ('streaming',('incremental','single_prefix','final_only')),
                              ('queue_source',('http_waiters','turn_queue'))]:
            value=data.get(field)
            result[field]=value if value in choices else perf.UNKNOWN
        def number(v):return v if type(v) in (float,int) and 0<=v<10**12 else None
        for field in ('queue_length','requests_in_flight','samples','average_latency_ms'):
            result[field]=number(data.get(field))
        timings=data.get('last_ms')
        result['last_ms']={k:number(timings.get(k)) for k in perf.STAGES} if isinstance(timings,dict) else {}
        profiles=data.get('profiles')
        result['profiles']=[m for m in PRESETS if isinstance(profiles,list) and m in profiles]
        result['confirmed_profiles']=perf.UNKNOWN
        core=data.get('core')
        if isinstance(core,dict):
            requested=core.get('requested_profiles')
            if isinstance(requested,dict):
                result['requested_profiles']=caps.sanitized(requested)
            state=core.get('discovery')
            result['discovery']=state if state in ('DISCOVERED','TEMPORARY') else 'UNVERIFIED'
            result['reconciliation_required']=core.get('reconciliation_required') is True
            if result['reconciliation_required']:result['ready']=False
        error=data.get('last_error')
        result['last_error']=error if error in perf.ERRORS else None
        if result['pending_verification'] is True or result['browser'] is False or result['authorized'] is False:
            result['ready']=False
    except (HTTPException,OSError,ValueError,RecursionError):pass
    finally:client.close()
    return result

async def start(driver, *, media_route=None, capability_source=None):
    grant=os.environ.pop('DOT_AUTO_DESCRIPTION_SHA256',None)
    if isinstance(driver,Browser):await driver.start(ROOT)
    perf.bind_state(driver,ROOT)
    api=app(ROOT,private_key(ROOT/'key'),driver,media_route=media_route,description_grant=grant,
            capability_source=capability_source)
    instrument(api,driver)
    if isinstance(driver,Accessible):
        await driver.warm()
        async def shutdown_worker(_):await driver.close()
        api.on_cleanup.append(shutdown_worker)
    if isinstance(driver,Browser):
        async def shutdown(_):await driver.close()
        api.on_cleanup.append(shutdown)
    return api

def main(cmd,*args):
    if cmd not in LEGACY:
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from provider.setup import main as lifecycle
        return lifecycle([cmd,*args])
    supervisor=os.environ.pop('DOT071_SUPERVISOR',None)
    if cmd=='serve' and supervisor:
        import ctypes,signal
        if sys.platform=='darwin':
            if os.getppid()!=int(supervisor):
                raise SystemExit('Supervisor unavailable')
        elif ctypes.CDLL(None).prctl(1,signal.SIGTERM,0,0,0) or os.getppid()!=int(supervisor):
            raise SystemExit('Supervisor unavailable')
    os.umask(0o077)
    if os.name=='nt':
        from ntboot import private_dir
        private_dir(ROOT)
    else:ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    if sys.platform=='darwin':
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from macos.paths import canonical
        try: resolved=canonical(ROOT)
        except (OSError, ValueError): raise SystemExit('private DOT_HOME required')
        if resolved!=ROOT.resolve() or ROOT.stat().st_uid!=os.getuid() or ROOT.stat().st_mode&0o077:raise SystemExit('private DOT_HOME required')
    elif os.name=='nt':
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from windows.win_os import private_ok
        if ROOT.resolve()!=ROOT or not private_ok(ROOT):raise SystemExit('private DOT_HOME required')
    elif ROOT.resolve()!=ROOT or ROOT.stat().st_uid!=os.getuid() or ROOT.stat().st_mode&0o077:raise SystemExit('private DOT_HOME required')
    marker=ROOT/'owner'
    if os.path.lexists(marker):
        info=marker.lstat()
        if os.name=='nt':
            from windows.win_os import private_ok
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=6
                    or not private_ok(ROOT)):raise SystemExit('invalid owner marker')
        elif (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_size!=6):raise SystemExit('invalid owner marker')
    if os.name=='nt':
        from core import windows_lock_fd
        guard=windows_lock_fd(ROOT/'provider.lock')
    else:
        guard=os.open(ROOT,os.O_DIRECTORY|os.O_RDONLY)
    if cmd=='setup':
        try:
            fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            installed=marker.exists()
            if installed and marker.read_text()!='dot061':raise SystemExit('not our directory')
            if not installed and any(p for p in ROOT.iterdir() if os.name!='nt' or p.name!='provider.lock'):raise SystemExit('choose empty DOT_HOME')
            # prepare() treats owner as proof of completed initialization.
            setup()
            if not installed:atomic(marker,'dot061')
            print('Dot Local',url,ROOT,flush=True)
        finally:
            os.close(guard)
        return
    if not marker.exists() or marker.read_text()!='dot061':raise SystemExit('run setup first')
    if cmd=='autopilot':
        from repair_task import main as repair
        return repair(ROOT,port,args)
    if cmd in ('hermes','opencode'):
        # A launcher process can host many chats. Only a client/operator
        # with an explicit one-chat ID can opt into stored continuation.
        conversation=os.environ.setdefault('DOT_CHAT_BINDING',AUTO_MODEL)
        binding({'X-Dot-Binding':conversation})
        os.environ['DOT_LOCAL_API_KEY']=private_key(ROOT/'key')
        if cmd=='hermes':
            os.environ['HERMES_HOME']=str(ROOT/'hermes')
            args=tuple(hermes_args(args))
        else:
            os.environ['OPENCODE_CONFIG']=str(ROOT/'opencode.json')
            from oc_tail import json_run,run
            checked=json_run(args)
            if checked is not None:
                raise SystemExit(run(checked,recover=os.environ.get('DOT_OPENCODE_RECOVER')=='export',first_timeout=300))
        os.execvp(cmd,[cmd,*args])
    if cmd=='doctor':
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        result=doctor(private_key(ROOT/'key'),verify_peer=True)
        print(json.dumps(result,indent=2))
        if result['ready'] is False:raise SystemExit(1)
        return
    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if cmd=='remove':
        backup=ROOT.with_name(ROOT.name+'.disabled-'+secrets.token_hex(4));ROOT.rename(backup);print('Retained private data at',backup);return
    if cmd=='pair' or cmd=='serve' and args in (('--desktop',),('--accessible',)):
        # No fallback from Browser. Require fresh explicit consent for both
        # pairing and serving on this particular isolated display/profile.
        display=os.environ.get('DISPLAY','')
        if (not sys.platform.startswith('linux') or not __import__('re').fullmatch(r':[0-9]+(?:\.0)?',display)
                or os.environ.get('DOT_LEGACY_DEDICATED_DISPLAY')!=display or (ROOT/'browser-target071').exists()):
            raise SystemExit('Legacy clipboard disabled: use Browser or a separate dedicated X11 profile and explicit display consent')
        if cmd=='pair':
            atomic(ROOT/'display',Desktop('').locate())
            atomic(ROOT/'legacy-display',display)
            return
        if (ROOT/'legacy-display').read_text()!=display:raise SystemExit('Wrong dedicated display')
    if cmd!='serve':raise SystemExit('setup | pair | serve [--desktop] | doctor | hermes | opencode | remove; stop with Ctrl+C')
    if args==('--accessible',):
        driver=Accessible((ROOT/'display').read_text())
        driver.guard_fd=guard
    elif args==('--desktop',):driver=Desktop((ROOT/'display').read_text())
    elif len(args)==3 and args[0]=='--attach-existing':
        driver=Browser()
        driver.attach_path=Path(args[1])
        driver.existing_pin=args[2]
        if not __import__('re').fullmatch('[a-f0-9]{64}',driver.existing_pin):
            raise SystemExit('Expected explicit Dot URL digest')
    elif len(args)==2 and args[0]=='--attach':
        driver=Browser()
        driver.attach_path=Path(args[1])
    elif not args:driver=Browser()
    else:raise SystemExit('unknown transport')
    if supervisor and sys.platform=='darwin':
        import signal,threading,time
        def watch_parent():
            while os.getppid()==int(supervisor):time.sleep(.25)
            os.kill(os.getpid(),signal.SIGTERM)
        threading.Thread(target=watch_parent,daemon=True).start()
    if sys.platform=='darwin':
        # Before sign-in aiohttp has no handler yet, and a plain exit would leave Chrome running.
        import signal
        signal.signal(signal.SIGTERM,signal.default_int_handler)
    from contextlib import nullcontext
    if sys.platform=='darwin':
        from macos.runtime import ownership
    with ownership(ROOT) if sys.platform=='darwin' else nullcontext():
        web.run_app(start(driver),host='127.0.0.1',port=port,access_log=None)
if __name__=='__main__':main(*sys.argv[1:])
