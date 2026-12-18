"""One exclusive, already signed-in Dot desktop per worker. No private API."""
import asyncio, time, hashlib, subprocess, re, secrets, json
from contextlib import aclosing
from functools import wraps
from time import sleep
if __package__:
    from . import performance070 as perf
else:
    import performance070 as perf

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


def exclusive(source):
    """One reader and one send boundary. Never reopen a turn to recover a read."""
    @wraps(source)
    async def turn(self,prompt,tag,cancel,**kwargs):
        state=perf.stats(self)
        require(not state.busy and not state.pending,'busy or verify delivery')
        require(not state.mismatch and (not state.target or perf.fingerprint(self)==state.target),'wrong parent')
        require('images' not in kwargs or isinstance(self,Browser),'images unsupported by transport')
        require(re.fullmatch('[a-zA-Z0-9_-]{1,128}',tag) and tag not in state.tags,'unsafe turn tag')
        require(prompt.strip() and 'B'+tag+'|' not in prompt and '|E'+tag not in prompt,'unsafe prompt')
        require(not cancel.is_set(),'cancelled before submit')
        timing=perf.begin(self,tag)
        previous='';ok=False;error='transport_failure'
        try:
            async with aclosing(source(self,prompt,tag,cancel,**kwargs)) as stream:
                async for value in stream:
                    require(not cancel.is_set(),'cancelled locally')
                    require(value.startswith(previous),'source changed during delivery')
                    if value==previous:continue
                    previous=value
                    timing.observe(value,self.observed_at or time.monotonic(),self.terminal)
                    yield value
            require(self.terminal and previous and not cancel.is_set(),'unconfirmed delivery')
            ok=True;error=None
        except (GeneratorExit,asyncio.CancelledError):
            cancel.set();raise
        except TransportError:
            raise
        except Exception as exc:
            if isinstance(exc,(TimeoutError,asyncio.TimeoutError)):error='timeout'
            raise TransportError('verify delivery' if state.pending else 'transport unavailable') from None
        finally:
            if cancel.is_set():error='cancelled_locally'
            elif state.pending and not ok:error='verify_delivery'
            perf.finish(self,ok,error)
    return turn


class Desktop:
    def __init__(self,url_hash):self.url_hash=url_hash
    def x(self,*args):return subprocess.check_output(['xdotool',*args],stderr=subprocess.DEVNULL,timeout=4).decode().strip()
    def guard(self):
        require(self.x('getactivewindow')==self.win and self.x('getactivewindow','getwindowname')=='Dot - Google Chrome','Dot not focused')
    def put(self,v):
        subprocess.run(['xclip','-selection','clipboard'],input=v.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=3)
        # Wait for actual clipboard ownership, not a fixed delay per operation.
        for delay in (0,.02,.04,.08,.14):
            if delay:sleep(delay)
            if self.get()==v.strip():return
        raise TransportError('clipboard conflict')
    def get(self):return subprocess.check_output(['xclip','-selection','clipboard','-o'],stderr=subprocess.DEVNULL,timeout=4).decode().strip()
    def layout(self):
        import os
        geo=self.x('getactivewindow','getwindowgeometry')
        require(isinstance(geo,str),'missing geometry')
        match=re.search(r'(?:^|\bGeometry:\s*)(\d+)x(\d+)\s*$',geo)
        if match is None:raise TransportError('unknown window geometry')
        size=match.groups()
        if size==('1600','1000'):return (('715','963'),('475','820'))
        require(size==('1100','850'),'unsupported Dot window size')
        raw=os.environ.get('DOT_SMALL_POINTS','')
        require(re.fullmatch(r'[0-9]{1,4}(?:,[0-9]{1,4}){3}',raw),'calibrate DOT_SMALL_POINTS first')
        x,y,a,b=map(int,raw.split(','))
        require(0<x<1100 and 0<a<1100 and 120<b<y<850,'invalid small window points')
        return ((str(x),str(y)),(str(a),str(b)))
    def click_area(self,index):
        self.guard();points=self.layout()
        require(points==getattr(self,'points',None),'window geometry changed')
        self.guard();self.x('mousemove','--window',self.win,*points[index],'click','1')
    def locate(self):
        current=self.x('getactivewindow')
        require(current==getattr(self,'win',current),'Dot window changed')
        self.win=current;self.guard()
        points=self.layout()
        require(points==getattr(self,'points',points),'window geometry changed')
        self.points=points
        self.put(secrets.token_hex(16))
        self.guard();self.x('key','ctrl+l')
        try:
            for delay in (.06,.20,.40,.65):
                sleep(delay);self.guard();self.x('key','ctrl+c')
                for _ in range(5):
                    sleep(.025);url=self.get()
                    if url.startswith('https://chatgpt.com/dots/'):
                        return hashlib.sha256(url.encode()).hexdigest()
            raise TransportError('not Dot')
        finally:
            self.guard();self.x('key','Escape');self.guard()
    def selected(self):
        token=secrets.token_hex(16);self.put(token)
        self.guard();self.x('key','ctrl+a');sleep(.035);self.guard();self.x('key','ctrl+c')
        try:
            # Probe early, but retain the full timeout for a slow X11 owner.
            for delay in (.025,.04,.08,.14,.24,.36,.51):
                sleep(delay);self.guard();value=self.get()
                if value!=token:return value
            return ''
        finally:self.guard();self.x('key','Right')
    @staticmethod
    def owns(actual,wanted):return bool(wanted) and actual==wanted
    def send(self,prompt):
        require(self.locate()==self.url_hash,'wrong Dot tab');self.click_area(0);sleep(.28);self.guard()
        require(not self.selected(),'draft present');self.guard()
        for start in range(0,len(prompt),2500):
            if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before paste')
            require(self.locate()==self.url_hash,'wrong Dot tab before paste')
            self.click_area(0);self.guard();self.x('key','ctrl+End');self.guard()
            chunk=prompt[start:start+2500];self.put(chunk)
            require(self.get()==chunk.strip(),'clipboard conflict');self.guard();self.x('key','ctrl+v')
            # X11 alone has no DOM acknowledgement, unlike Browser and Accessible.
            if start+2500<len(prompt):sleep(2.2)
        sleep(.45)
        require(self.owns(self.selected(),prompt),'draft mismatch; inspect before retry')
        require(self.locate()==self.url_hash,'wrong Dot tab before submit')
        self.click_area(0);self.guard()
        require(self.owns(self.selected(),prompt),'draft changed')
        self.guard()
        if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before submit')
        perf.sending(self);self.guard()
        if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before submit')
        self.x('key','Return');self.submitted_at=time.monotonic();self.put(' ')
    def read(self):
        require(self.locate()==self.url_hash,'wrong Dot tab before read')
        self.guard();self.click_area(1);sleep(.14)
        try:
            value=self.selected();self.observed_at=time.monotonic();self.guard();return value
        finally:self.guard();self.x('key','Escape');self.put(' ')
    async def probe(self):
        # Doctor must not steal focus or touch the clipboard to inspect a URL.
        state=perf.stats(self)
        focused=await asyncio.to_thread(self.x,'getactivewindow','getwindowname')=='Dot - Google Chrome'
        state.browser=True if focused else perf.UNKNOWN
        state.ready=perf.UNKNOWN if focused else False
    async def _run(self,fn,*args):
        task=asyncio.create_task(asyncio.to_thread(fn,*args))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            self.cancel.set()
            await asyncio.gather(task,return_exceptions=True)
            raise
    @exclusive
    async def turn(self,prompt,tag,cancel):
        self.cancel=cancel
        await self._run(self.send,prompt)
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            require(not cancel.is_set(),'cancelled locally')
            text,self.terminal=frame(await self._run(self.read),tag)
            if text is not None:yield text
            if self.terminal:return
            await asyncio.sleep(.05 if text else .15)
        raise TransportError('reply timeout; verify Dot before resuming')


class Browser:
    """Dedicated local browser; reuse the page, never a draft or an observer."""
    supports_images=True
    edit_selector='[contenteditable=true]:visible,textarea:visible'
    send_selector='button[data-testid=send-button]:visible,button[aria-label="Send prompt"]:visible'
    value='e => e.value ?? e.innerText'
    async def start(self,state):
        from playwright.async_api import async_playwright
        self.driver=await async_playwright().start()
        self.context=await self.driver.chromium.launch_persistent_context(str(state/'browser'),headless=False,channel='chrome',args=['--disable-background-networking'])
        self.page=self.context.pages[0];await self.page.goto('https://chatgpt.com/')
        await asyncio.to_thread(input,'Open a dedicated Dot chat in this window and press Enter: ')
        self.url=self.page.url;require(self.url.startswith('https://chatgpt.com/dots/'),'not Dot')
        await self.probe()

    async def probe(self):
        page=self.page;state=perf.stats(self)
        state.browser=not page.is_closed()
        state.authorized=perf.UNKNOWN;state.ready=False
        if not state.browser:
            state.error='browser_offline';return
        login=page.locator('[data-testid=login-button]:visible,input[type=password]:visible')
        if page.url.startswith('https://chatgpt.com/auth/') or await login.count():
            state.authorized=False;state.error='login_required';return
        if page.url!=self.url or not await page.evaluate('url => location.href===url && document.hasFocus() && !document.hidden',self.url):
            state.error='binding_or_focus';return
        edit=page.locator(self.edit_selector)
        if await edit.count()!=1 or not await edit.is_editable():return
        if (await edit.evaluate(self.value)).strip() or await self.has_attachments():state.error='draft';return
        if await page.locator('[data-testid=stop-button]:visible').count():return
        state.ready=True;state.warm=True
        if await page.locator('[data-testid=profile-button]:visible,[data-testid=accounts-profile-button]:visible').count():
            state.authorized=True
        if state.error in ('browser_offline','binding_or_focus','draft','login_required'):state.error=None

    async def guard(self):
        page=self.page
        require(not page.is_closed() and page.url==self.url and self.url.startswith('https://chatgpt.com/dots/'),'wrong tab')
        require(await page.evaluate('''url => location.href===url && document.hasFocus() && !document.hidden &&
            !Array.from(document.querySelectorAll('[data-testid=login-button],input[type=password],[data-testid=stop-button]')).some(e=>e.getClientRects().length)''',self.url),'Dot not ready or focused')

    async def has_attachments(self):
        from vision070_ui import _CARD, _ROOT
        return await self.page.evaluate('''([root,card]) =>
            Array.from(document.querySelectorAll('textarea,[contenteditable=true]')).some(e=>e.closest(root)?.querySelector(card)) ||
            Array.from(document.querySelectorAll('input[type=file]')).some(e=>e.files.length) ||
            Array.from(document.querySelectorAll('[data-testid=remove-file],[data-testid=remove-attachment],button[aria-label="Remove file"],button[aria-label="Remove attachment"]')).some(e=>e.getClientRects().length)''',[_ROOT,_CARD])

    async def wait_change(self,tag,previous,remaining):
        # Only the rendered response article containing this turn's nonce.
        # Do not let a footer, a user echo or an unrelated live region leak in.
        return await self.page.evaluate('''([mark,last,url,ms]) => new Promise(resolve => {
            let timer;
            const finish = value => { observer.disconnect(); clearTimeout(timer); resolve(value); };
            const read = () => {
                if(location.href!==url || !document.hasFocus() || document.hidden ||
                   Array.from(document.querySelectorAll('[data-testid=login-button],input[type=password]')).some(e=>e.getClientRects().length)) return finish(null);
                const articles=document.querySelectorAll('article,[role=article],[data-message-author-role=assistant]');
                let result;
                for (let i=articles.length-1;i>=0;i--) {
                    const node=articles[i];
                    if (!node.isConnected || !node.getClientRects().length ||
                        node.closest('[data-message-author-role=user]') ||
                        node.querySelector('[data-message-author-role],article,[role=article],textarea,[contenteditable=true]')) continue;
                    if (!node.textContent.includes(mark)) continue;
                    const rendered=node.innerText, offset=rendered.indexOf(mark);
                    if (offset<0) continue;
                    if (result!==undefined || rendered.indexOf(mark,offset+1)!==-1) return finish(null);
                    result=rendered.slice(offset);
                }
                if(result!==undefined && result!==last) finish(result);
            };
            const observer=new MutationObserver(read);
            observer.observe(document.documentElement,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['hidden','class','style']});
            timer=setTimeout(()=>finish(false),ms);read();
        })''',['B'+tag+'|',previous,self.url,int(min(remaining,1)*1000)])

    async def _submit(self,prompt,images,cancel,tag):
        page=self.page
        edit=page.locator(self.edit_selector)
        # A transient context loss is retryable only before touching the composer.
        for attempt in range(2):
            try:
                await self.guard()
                count,dirty,stale=await asyncio.gather(edit.count(),self.has_attachments(),
                    page.evaluate('mark=>document.body.textContent.includes(mark)','B'+tag+'|'))
                require(count==1,'ambiguous composer')
                require(not dirty,'attachment already present')
                require(not stale,'stale frame')
                require(not (await edit.evaluate(self.value)).strip(),'draft present')
                break
            except TransportError:raise
            except Exception:
                if attempt or page.is_closed() or page.url!=self.url:raise
                await page.wait_for_load_state('domcontentloaded',timeout=2000)
        require(not cancel.is_set(),'cancelled before fill')
        await self.guard();await edit.fill(prompt,timeout=3000)
        require((await edit.evaluate(self.value)).strip()==prompt,'draft mismatch')
        if images:
            await self.guard();require(not cancel.is_set(),'cancelled before upload')
            try:
                from vision070 import attach
                start=time.monotonic()
                await asyncio.wait_for(attach(page,images),30)
                timing=perf.stats(self).active
                assert timing is not None
                timing.values['upload']=perf.ms(start,time.monotonic())
            except Exception:raise TransportError('image attachment failed') from None
        await self.guard()
        submit=page.locator(self.send_selector)
        editors,buttons=await asyncio.gather(edit.count(),submit.count())
        require(editors==buttons==1,'ambiguous composer or send button')
        value,enabled=await asyncio.gather(edit.evaluate(self.value),submit.is_enabled())
        require(value.strip()==prompt,'draft mismatch')
        require(enabled,'send unavailable')
        await self.guard();require(not cancel.is_set(),'cancelled before submit')
        # Pin the elements: never let an auto-wait retarget a replacement button.
        button,composer=await asyncio.gather(submit.element_handle(timeout=1500),edit.element_handle(timeout=1500))
        await button.click(trial=True,timeout=1500)
        await self.guard()
        require(not cancel.is_set(),'cancelled before submit')
        from vision070_ui import _ROOT, _CARD, _STATE
        names=None
        if images:
            import vision070
            validate=getattr(vision070,'validate_images',None)
            if validate:
                validate(images)
                names=[p['name'] for p in images]
        perf.sending(self)
        # Re-read the exact cards and editor atomically with the click. A
        # chooser may clear FileList; confirmed cards must still be present.
        sent=await page.evaluate('''([button,edit,prompt,url,scope,card,names]) => {
            if(location.href!==url || !document.hasFocus() || document.hidden || !edit.isConnected ||
                !button.isConnected || button.disabled || button.getAttribute('aria-disabled')==='true' ||
                !button.getClientRects().length || !edit.getClientRects().length ||
                (edit.value ?? edit.innerText).trim()!==prompt) return false;
            const root=edit.closest(scope);
            if(names && (!root || !root.contains(button) ||
               (''' + _STATE + ''')({root,edit,url,scope,card,names})!=='confirmed')) return false;
            if(!names && (root?.querySelector(card) ||
               [...document.querySelectorAll('input[type=file]')].some(e=>e.files.length))) return false;
            button.click();return true;
        }''',[button,composer,prompt,self.url,_ROOT,_CARD,names])
        require(sent,'submit guard failed')
        self.submitted_at=time.monotonic()

    @exclusive
    async def turn(self,prompt,tag,cancel,images=None):
        try:
            await asyncio.wait_for(self._submit(prompt,images,cancel,tag),45)
        except Exception:
            # A lost click acknowledgement can still leave a confirmed reply.
            if not perf.stats(self).pending:raise
        deadline=time.monotonic()+(120 if self.submitted_at else 5)
        last=None;recoveries=0
        while time.monotonic()<deadline:
            require(not cancel.is_set(),'cancelled locally')
            require(self.page.url==self.url and not self.page.is_closed(),'wrong tab')
            try:
                changed=await asyncio.wait_for(self.wait_change(tag,last,deadline-time.monotonic()),3)
            except Exception:
                if recoveries or self.page.is_closed() or self.page.url!=self.url:raise
                recoveries+=1
                await self.page.wait_for_load_state('domcontentloaded',timeout=2000)
                continue  # reattach only the reader to the same tagged response
            self.observed_at=time.monotonic()
            require(changed is not None and self.page.url==self.url,'changed tab or ambiguous response')
            if changed is False:continue
            last=changed
            text,self.terminal=frame(last,tag)
            if text is not None:yield text
            if self.terminal:return
        raise TransportError('reply timeout; verify Dot before resuming')


class Accessible:
    """Reusable AT-SPI process. Every turn rediscovers and validates its targets."""
    def __init__(self,url_hash):
        from pathlib import Path
        self.url_hash=url_hash
        self.command=['/usr/bin/python3','-IB',str(Path(__file__).with_name('access.py'))]
        self.proc=None

    async def _spawn(self,persistent):
        fd=getattr(self,'guard_fd',None)
        return await asyncio.create_subprocess_exec(*self.command,*(['--worker'] if persistent else []),
            pass_fds=(fd,) if fd is not None else (),stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,limit=1048576)

    async def probe(self):
        # A separate read-only process never races the live request pipe.
        state=perf.stats(self)
        proc=await asyncio.create_subprocess_exec(*self.command,'--probe',
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        try:
            out,_=await proc.communicate(json.dumps({'hash':self.url_hash}).encode())
            available=proc.returncode==0 and json.loads(out)['kind']=='available'
            state.browser=True if available else perf.UNKNOWN
            state.ready=available
            state.warm=bool(self.proc and self.proc.returncode is None)
        finally:
            if proc.returncode is None:
                try:proc.kill()
                except ProcessLookupError:pass
                await proc.wait()

    async def close(self):
        proc,self.proc=self.proc,None
        perf.stats(self).warm=False
        if proc:
            if proc.returncode is None:
                if proc.stdin:proc.stdin.close()
                try:await asyncio.wait_for(proc.wait(),.15)
                except asyncio.TimeoutError:
                    try:proc.kill()
                    except ProcessLookupError:pass
            await proc.wait()

    async def warm(self):
        if self.proc and self.proc.returncode is None:return
        await self.close()
        self.proc=await self._spawn(True)
        try:
            assert self.proc.stdout
            ready=json.loads(await asyncio.wait_for(self.proc.stdout.readline(),5))
            require(ready['kind']=='ready','worker not ready')
            perf.stats(self).warm=True
        except BaseException:
            await self.close();raise

    @exclusive
    async def turn(self,prompt,tag,cancel):
        # The shipped worker uses prepare/commit. Preserve the old one-shot
        # protocol for explicitly supplied legacy helpers.
        persistent=self.proc is not None or self.command[-1].endswith('/access.py')
        start=time.monotonic();complete=False
        try:
            if persistent:await self.warm()
            else:self.proc=await self._spawn(False)
            proc=self.proc
            assert proc and proc.stdin and proc.stdout
            timing=perf.stats(self).active
            assert timing is not None
            timing.values['worker_start']=perf.ms(start,time.monotonic())
            require(not cancel.is_set(),'cancelled before worker')
            if not persistent:perf.sending(self)
            proc.stdin.write((json.dumps(dict(hash=self.url_hash,tag=tag,prompt=prompt))+'\n').encode())
            await asyncio.wait_for(proc.stdin.drain(),5)
            if not persistent:proc.stdin.close()
            deadline=time.monotonic()+145
            prepared=False
            while True:
                require(not cancel.is_set(),'cancelled locally')
                require(time.monotonic()<deadline,'worker timeout')
                try:line=await asyncio.wait_for(proc.stdout.readline(),.1)
                except asyncio.TimeoutError:continue
                if not line:
                    require(not persistent and await asyncio.wait_for(proc.wait(),3)==0 and self.terminal,'accessibility delivery unresolved')
                    return
                data=json.loads(line);kind=data['kind']
                require(not persistent or data.get('tag')==tag,'worker turn mismatch')
                if kind=='prepared':
                    require(persistent and not prepared and not cancel.is_set(),'invalid prepare')
                    perf.sending(self);prepared=True
                    proc.stdin.write((json.dumps({'submit':tag})+'\n').encode())
                    await asyncio.wait_for(proc.stdin.drain(),2)
                elif kind=='submitted':
                    require((prepared or not persistent) and self.submitted_at is None,'invalid submit')
                    self.submitted_at=data['at']
                elif kind=='text':
                    require((not persistent or self.submitted_at is not None) and not self.terminal,'invalid observation')
                    self.observed_at=data.get('at',time.monotonic())
                    value,self.terminal=frame(data['value'],tag)
                    require(value is not None,'missing frame')
                    yield value
                elif kind=='done':
                    require(persistent and self.terminal,'missing terminal frame')
                    complete=True;return
                else:require(kind=='echo','worker failure')
        finally:
            if not complete:await self.close()
