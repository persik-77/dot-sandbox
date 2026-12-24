import os,sys,json
from pathlib import Path
sys.path.insert(0,'/usr/local/lib/hermes-agent')
import hermes_bootstrap  # noqa: F401 - import has side effects
key=Path('/etc/dot-return/access').read_text().strip()
root=Path(__file__).resolve().parent/'dot-sandbox-profile';root.mkdir(mode=0o700,exist_ok=True);os.chdir(root)
os.environ.clear();os.environ.update(PATH='/usr/bin:/bin',HOME=str(root),HERMES_HOME=str(root),LANG='C.UTF-8',DOT_LOOPBACK_KEY=key)
from run_agent import AIAgent
from tools.registry import registry
from hermes_cli.providers import resolve_custom_provider
cfg=json.loads((root/'config.yaml').read_text());ep=resolve_custom_provider('custom:dot',cfg['custom_providers']);assert ep.base_url=='http://127.0.0.1:18832/v1'
sys.path.insert(0,str(Path(__file__).resolve().parent))
from return_channel import snapshot
payload=json.loads(sys.stdin.buffer.read(131073))
if set(payload)!={'files','question','id'} or not isinstance(payload['question'],str) or not 1<=len(payload['question'])<=8000 or not isinstance(payload['files'],dict):raise ValueError('input')
import re
if not re.fullmatch('[a-z0-9-]{8,40}',payload['id']):raise ValueError('request id')
run=snapshot(payload['files']);calls=[];tools=[]
def bind(name):
 def local(args,**kw):
  result=run(name,args);calls.append(name);return json.dumps(dict(value=result))
 fields={} if name=='dot_list' else {('text' if name=='dot_find' else 'file'):{'type':'string'}}
 spec=dict(name=name,description={'dot_find':'Find literal text, return file and line numbers.','dot_stats':'Return bytes and lines.','dot_json_keys':'List sorted top-level JSON object keys.'}.get(name,'List, read or hash approved input by file name.'),parameters=dict(type='object',properties=fields,required=list(fields)))
 registry.register(name=name,toolset='dot_snapshot',schema=spec,handler=local);tools.append(dict(type='function',function=spec))
for name in ['dot_list','dot_read','dot_sha256','dot_find','dot_stats','dot_json_keys']:bind(name)
a=AIAgent(model='astra-6.2-ultra',provider='custom:dot',api_mode='chat_completions',base_url=ep.base_url,api_key=key,enabled_toolsets=['dot_snapshot'],skip_context_files=True,skip_memory=True,skip_background_review=True,load_soul_identity=False,max_iterations=6,quiet_mode=True,save_trajectories=False,run_budget_seconds=280)
a.tools=tools
r=a.run_conversation('Request '+payload['id']+': '+payload['question'],system_message='Use only the attached read-only snapshot.')
if not r.get('final_response') or r.get('error'):raise SystemExit('HOLD')
print(json.dumps(dict(answer=r['final_response'],tools=calls),ensure_ascii=False))
