import sys,os,io,subprocess,re,time,json,hashlib,hmac,sqlite3,shutil
from pathlib import Path
from http.server import BaseHTTPRequestHandler,HTTPServer
from PIL import ImageGrab
sys.path.insert(0,str(Path(__file__).resolve().parent))
from return_channel import WorkspaceReturn,need,pack,parse
from return_channel import NAMES,unwrap
slot=int(os.environ.get('DOT_SLOT','1'));port={1:18832,3:18833,4:18834,9:18839}[slot]
if slot!=1:os.environ['XAUTHORITY']=os.environ['CREDENTIALS_DIRECTORY']+'/xauth'
state=Path(os.environ.get('STATE_DIRECTORY','/var/lib/dot-return'));workspace=Path('/run/dot-work');key=(Path(os.environ['CREDENTIALS_DIRECTORY'])/'access').read_text().strip();need(len(key)==64)
def x(*args):return subprocess.check_output(['xdotool',*args],timeout=10).decode().strip()
def focus():
 w=x('search','--onlyvisible','--name','^Dot - Google Chrome$');need(w.isdigit());x('windowactivate','--sync',w);need(x('getactivewindow')==w);return w
def ocr(top,bottom):
 im=ImageGrab.grab(xdisplay=os.environ['DISPLAY']);need(im.size==(1600,1000));b=io.BytesIO();im.crop((580,top,1150,bottom)).save(b,'PNG');return subprocess.check_output(['tesseract','stdin','stdout','--psm','6'],input=b.getvalue(),timeout=6,stderr=subprocess.DEVNULL).decode().strip()
def send(name):
 w=focus();x('mousemove','712','958');time.sleep(.4)
 need('a message' in ocr(930,995).lower());x('click','1','type','--delay','80','@Dot');time.sleep(1)
 y=797 if slot==1 else 905; label='Dot Sandbox' if slot==1 else f'Dot Sandbox {slot}'
 need((label+' Coding tools' if slot==1 else label+' Isolated') in ocr(y-25,y+23) and x('getactivewindow')==w)
 x('mousemove','716',str(y),'click','1');time.sleep(.5);need(label in ocr(930,995))
 msg=f'Direct Dot only. No delegation, Codex or Work. Use Dot Sandbox MCP to read AP100/provider32/{name}/input.json. Write exactly one JSON object with challenge and request copied verbatim to AP100/provider32/{name}/out/reply.json. If user asks for an offered tool and still needs a result, include tool_calls as an OpenAI function call array with id call_{name[-10:]}, type function, use exact offered name and arguments encoded as JSON string, unique ID per call instead of content. Do not execute it. When all results are available, include content as answer string instead. No retries or other files.'
 need(x('getactivewindow')==w);x('type','--clearmodifiers','--delay','2',msg);need(x('getactivewindow')==w);x('key','Return');print('submitted',name,flush=True)
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def setup(self):super().setup();self.connection.settimeout(8)
 def reply(self,status,data,mime='application/json'):
  self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.send_header('x-should-retry','false');self.end_headers();self.wfile.write(data)
 def do_GET(self):
  if not re.fullmatch(r'/receipt/job-[a-z0-9-]{5,48}',self.path) or self.headers.get('Host')!=f'127.0.0.1:{port}' or self.headers.get('Origin') or not hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+key).encode()):return self.reply(403,b'{}')
  row=api.db.execute('SELECT wire FROM receipts WHERE req=?',(self.path.split('/')[-1],)).fetchone()
  self.reply(200,row[0]) if row else self.reply(404,b'{}')
 def do_POST(self):
  if self.path!='/v1/chat/completions' or self.headers.get('Host')!=f'127.0.0.1:{port}' or self.headers.get('Origin') or not hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+key).encode()):return self.reply(403,b'{}')
  try:
   n=int(self.headers['Content-Length']);need(0<n<=131072 and not self.headers.get('Transfer-Encoding'));v=parse(self.rfile.read(n));need(v['model']=='astra-6.2-ultra');msgs=[]
   for m in v['messages']:
    if m['role']=='system':continue
    a={k:m[k] for k in ('role','content','tool_calls','tool_call_id') if k in m and (m[k] or k=='content')}
    if a.get('tool_calls'):
     a['content']=None
     for call in a['tool_calls']:
      call['function']=unwrap(call['function'])
    msgs.append(a)
   tools=[t for t in v.get('tools',[]) if t['function']['name'] in NAMES];need(len(tools)==len(v.get('tools',[])))
   body=dict(model=v['model'],messages=msgs,tools=tools,stream=v.get('stream',False));binding=self.headers.get('X-Dot-Binding') or hashlib.sha256(pack(msgs[0])).hexdigest();req=self.headers.get('Idempotency-Key') or hashlib.sha256(pack([binding,msgs])).hexdigest()
   print('input',len(msgs),len(tools),flush=True);wire=api.complete(body,req,binding)
   print('returned',req[:8],flush=True)
  except Exception as e:
   import traceback
   print(type(e).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(e.__traceback__)][-4:],flush=True);return self.reply(409,b'{"error":{"message":"HOLD: inspect turn before retry"}}')
  self.reply(200,wire,'text/event-stream' if body['stream'] else 'application/json')
api=WorkspaceReturn(workspace,state/'history.db',65532,send,100)
HTTPServer(('127.0.0.1',port),Handler).serve_forever()