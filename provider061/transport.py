"""One exclusive, already signed-in Dot desktop per worker. No private API."""
import asyncio, time, os, hashlib, subprocess, re, secrets
from time import sleep

class TransportError(Exception): pass

def require(ok, reason):
    if not ok: raise TransportError(reason)

def frame(page, tag):
    # The prompt never contains either full delimiter.
    start,end='B'+tag+'|','|E'+tag
    if start not in page:return None,False
    require(page.count(start)==1 and page.count(end)<=1 and (end not in page or page.index(start)<page.index(end)),'ambiguous response')
    text,sep,_=page.split(start,1)[1].partition(end)
    require(not sep or text.strip(),'empty terminal frame')
    if not sep:
        for n in range(len(end)-1,0,-1):
            if text.endswith(end[:n]):text=text[:-n];break
    return text,bool(sep)

class Desktop:
    def __init__(self,url_hash):self.url_hash=url_hash
    def x(self,*args):return subprocess.check_output(['xdotool',*args],timeout=4).decode().strip()
    def guard(self):
        require(self.x('getactivewindow')==self.win and self.x('getactivewindow','getwindowname')=='Dot - Google Chrome','Dot not focused')
    def put(self,v):
        subprocess.run(['xclip','-selection','clipboard'],input=v.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=3)
        # Wait for actual clipboard ownership, not a fixed delay per operation.
        for delay in (0,.02,.04,.08,.14):
            if delay:sleep(delay)
            if self.get()==v.strip():return
        raise TransportError('clipboard conflict')
    def get(self):return subprocess.check_output(['xclip','-selection','clipboard','-o'],timeout=4).decode().strip()
    def locate(self):
        current=self.x('getactivewindow')
        require(current==getattr(self,'win',current),'Dot window changed')
        self.win=current;self.guard()
        require('1600x1000' in self.x('getactivewindow','getwindowgeometry'),'requires 1600x1000')
        self.put(secrets.token_hex(16))
        self.x('key','ctrl+l')
        try:
            for delay in (.06,.20,.40,.65):
                sleep(delay);self.guard();self.x('key','ctrl+c')
                for _ in range(5):
                    sleep(.025);url=self.get()
                    if url.startswith('https://chatgpt.com/dots/'):
                        return hashlib.sha256(url.encode()).hexdigest()
            raise TransportError('not Dot')
        finally:
            self.x('key','Escape');self.guard()
    def selected(self):
        token=secrets.token_hex(16);self.put(token)
        self.x('key','ctrl+a');sleep(.12);self.x('key','ctrl+c')
        try:
            for delay in (.06,.10,.18,.32,.64):
                sleep(delay);value=self.get()
                if value!=token:return value
            return ''
        finally:self.x('key','Right')
    @staticmethod
    def owns(actual,wanted):return bool(wanted) and actual==wanted
    def send(self,prompt):
        require(self.locate()==self.url_hash,'wrong Dot tab');self.x('mousemove','715','963','click','1');sleep(.28);self.guard()
        require(not self.selected(),'draft present');self.guard()
        for start in range(0,len(prompt),2500):
            require(self.locate()==self.url_hash,'wrong Dot tab before paste')
            self.x('mousemove','715','963','click','1');self.x('key','ctrl+End');self.guard()
            chunk=prompt[start:start+2500];self.put(chunk)
            require(self.get()==chunk.strip(),'clipboard conflict');self.guard();self.x('key','ctrl+v')
            # Keep each intermediate clipboard stable until Chrome has consumed it.
            if start+2500<len(prompt):sleep(2.2)
        sleep(.45)
        require(self.owns(self.selected(),prompt),'draft mismatch; inspect before retry')
        require(self.locate()==self.url_hash,'wrong Dot tab before submit')
        self.x('mousemove','715','963','click','1');self.guard()
        require(self.owns(self.selected(),prompt),'draft changed')
        self.guard()
        if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before submit')
        self.x('key','Return');self.submitted_at=time.monotonic();self.put(' ')
    def read(self):
        self.guard();self.x('mousemove','475','820','click','1');sleep(.14)
        try:
            value=self.selected();self.observed_at=time.monotonic();self.guard();return value
        finally:self.x('key','Escape');self.put(' ')
    async def turn(self,prompt,tag,cancel):
        self.cancel=cancel
        try:await asyncio.to_thread(self.send,prompt)
        except subprocess.SubprocessError as e:raise TransportError('desktop send unresolved') from e
        deadline=time.monotonic()+120;prior=None
        while time.monotonic()<deadline:
            try:text,done=frame(await asyncio.to_thread(self.read),tag)
            except subprocess.SubprocessError as e:raise TransportError('desktop read unresolved') from e
            if text and text!=prior and not cancel.is_set():yield text;prior=text
            if done:return
            await asyncio.sleep(.05 if text else .15)
        raise TransportError('reply timeout; verify Dot before resuming')

class Browser:
    """Dedicated new local browser, user signs in interactively. DOM only."""
    async def start(self,state):
        from playwright.async_api import async_playwright
        self.driver=await async_playwright().start()
        self.context=await self.driver.chromium.launch_persistent_context(str(state/'browser'),headless=False,channel='chrome',args=['--disable-background-networking'])
        self.page=self.context.pages[0];await self.page.goto('https://chatgpt.com/')
        await asyncio.to_thread(input,'Open a dedicated Dot chat in this window and press Enter: ')
        self.url=self.page.url;require(self.url.startswith('https://chatgpt.com/dots/'),'not Dot')
    async def wait_change(self,tag,previous,remaining):
        # Observe rendered changes only. Do not copy the full conversation out of the page.
        return await self.page.evaluate("""([mark,last,url,ms]) => new Promise(resolve => {
            let timer;
            const finish = value => { observer.disconnect(); clearTimeout(timer); resolve(value); };
            const read = () => {
                if(location.href!==url) return finish(null);
                const body=document.body.innerText, i=body.indexOf(mark);
                if(i!==-1 && body.slice(i)!==last) finish(body.slice(i));
            };
            const observer=new MutationObserver(read);
            observer.observe(document.body,{childList:true,subtree:true,characterData:true});
            timer=setTimeout(()=>finish(null),ms);read();
        })""",['B'+tag+'|',previous,self.url,int(remaining*1000)])
    async def turn(self,prompt,tag,cancel):
        page=self.page;require(page.url==self.url,'wrong tab')
        edit=page.locator('[contenteditable=true]:visible,textarea:visible')
        require(await edit.count()==1,'ambiguous composer')
        value='e => e.value ?? e.innerText'
        require(not (await edit.evaluate(value)).strip(),'draft present');await edit.fill(prompt)
        require(page.url==self.url and (await edit.evaluate(value)).strip()==prompt,'draft mismatch');submit=page.locator('button[data-testid=send-button]:visible,button[aria-label="Send prompt"]:visible')
        require(await submit.count()==1 and await submit.is_enabled(),'send unavailable')
        require(not cancel.is_set(),'cancelled before submit')
        await submit.click(timeout=3000);self.submitted_at=time.monotonic()
        deadline=time.monotonic()+120;prior=None;last=None
        while time.monotonic()<deadline:
            require(page.url==self.url,'wrong tab')
            last=await self.wait_change(tag,last,deadline-time.monotonic())
            self.observed_at=time.monotonic()
            require(last is not None and page.url==self.url,'timeout or changed tab')
            text,done=frame(last,tag)
            if text and text!=prior and not cancel.is_set():yield text;prior=text
            if done:return
        raise TransportError('reply timeout')
class Accessible:
    """One helper process per turn; only tagged Dot text reaches the API."""
    def __init__(self,url_hash):
        from pathlib import Path
        self.url_hash=url_hash
        self.command=['/usr/bin/python3','-IB',str(Path(__file__).with_name('access.py'))]
    async def turn(self,prompt,tag,cancel):
        import json
        proc=await asyncio.create_subprocess_exec(*self.command,pass_fds=(self.guard_fd,) if hasattr(self,'guard_fd') else (),stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,limit=1048576)
        try:
            assert proc.stdin and proc.stdout
            proc.stdin.write((json.dumps(dict(hash=self.url_hash,tag=tag,prompt=prompt))+'\n').encode());await proc.stdin.drain();proc.stdin.close()
            deadline=time.monotonic()+145;done=False
            while True:
                line=await asyncio.wait_for(proc.stdout.readline(),deadline-time.monotonic())
                if not line:break
                data=json.loads(line)
                if data['kind']!='text':
                    if data['kind']=='submitted':self.submitted_at=data['at']
                    continue
                self.observed_at=data.get('at',time.monotonic())
                value,done=frame(data['value'],tag)
                if value and not cancel.is_set():yield value
            require(await asyncio.wait_for(proc.wait(),3)==0 and done,'accessibility delivery unresolved')
        finally:
            if proc.returncode is None:
                try:proc.kill()
                except ProcessLookupError:pass
                await proc.wait()