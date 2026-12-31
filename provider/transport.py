"""One exclusive, already signed-in Dot desktop per worker. No private API."""
import sys
import os
import asyncio, time, hashlib, subprocess, re, secrets, json
from contextlib import aclosing, suppress
from functools import wraps
from time import sleep
from typing import Any
if __package__:
    from . import performance as perf, binding as binding, timing as browser_timing
else:
    import performance as perf, binding as binding, timing as browser_timing

def reply_limit():
    value=os.getenv('DOT_REPLY_LIMIT','300')
    return min(600,max(120,int(value))) if re.fullmatch('[0-9]{1,4}',value) else 300


def route_limit(route):
    ceiling=reply_limit()
    if route not in ('auto','astra'):return ceiling
    value=os.getenv('DOT_'+route.upper()+'_TIMEOUT','')
    default=90 if route=='auto' else ceiling
    return min(ceiling,max(30,int(value) if re.fullmatch('[0-9]{1,4}',value) else default))


def extend_reply(deadline,hard,now,progress):
    return min(hard,max(deadline,now+90)) if progress else deadline


class TransportError(Exception): pass

class DraftRefusal(TransportError):
    """Positive, non-retryable refusal, before file handoff and send fence."""
    def __init__(self, *, rolled_back=False):
        self.rolled_back=rolled_back
        super().__init__('provider draft withdrawn' if rolled_back else 'draft present')

class UploadUnconfirmed(TransportError): pass

def require(ok, reason):
    if not ok: raise TransportError(reason)

def frame(page, tag, *, observe=None):
    # The prompt never contains either full delimiter.
    start,end='B'+tag+'|','|E'+tag
    if start not in page:return None,False
    require(page.count(start)==1 and page.count(end)<=1 and (end not in page or page.index(start)<page.index(end)),'ambiguous response')
    text,sep,_=page.split(start,1)[1].partition(end)
    require(not sep or text.strip(),'empty terminal frame')
    if not sep:
        # Keep the first pipe (ID boundary), never a tentative end marker
        # in the answer. A later pipe may itself be part of the end marker.
        bar=text.rfind('|')
        if bar>=0 and end.startswith(text[bar:]):
            text=text[:bar+1] if bar==text.find('|') else text[:bar]
    # Pin before another await, even if a subsequent history/connection
    # check discards the frame. Observation alone never validates an answer.
    if observe is not None:observe(text)
    return text,bool(sep)


def exclusive(source):
    """One reader and one send boundary. Never reopen a turn to recover a read."""
    @wraps(source)
    async def turn(self,prompt,tag,cancel,*,observe=None,**kwargs):
        state=perf.stats(self)
        require(not state.busy and not state.pending,'busy or verify delivery')
        require(not state.mismatch and (not state.target or perf.fingerprint(self)==state.target),'wrong parent')
        require('images' not in kwargs or isinstance(self,Browser),'images unsupported by transport')
        require(re.fullmatch('[a-zA-Z0-9_-]{1,128}',tag) and tag not in state.tags,'unsafe turn tag')
        require(prompt.strip() and 'B'+tag+'|' not in prompt and '|E'+tag not in prompt,'unsafe prompt')
        require(not cancel.is_set(),'cancelled before submit')
        if type(self) is Desktop:
            self.read_fault = None
            self.settled = None
            self.pasted = 0
            self.before_return = False
        timing=perf.begin(self,tag)
        previous='';ok=False;error='transport_failure'
        try:
            async with aclosing(source(self,prompt,tag,cancel,observe=observe,**kwargs)) as stream:
                async for value in stream:
                    require(not cancel.is_set(),'cancelled locally')
                    require(value.startswith(previous),'source changed during delivery')
                    observed=self.observed_at or time.monotonic()
                    if timing.values['first_frame'] is None:timing.values['first_frame']=perf.ms(timing.start,observed)
                    if self.terminal:timing.values['terminal']=perf.ms(timing.start,observed)
                    if value==previous:continue
                    previous=value
                    timing.observe(value,observed,self.terminal)
                    yield value
            require(self.terminal and previous and not cancel.is_set(),'unconfirmed delivery')
            ok=True;error=None
        except (GeneratorExit,asyncio.CancelledError):
            cancel.set();raise
        except DraftRefusal as ex:
            state.ready=False
            error='upload_failed' if ex.rolled_back else 'draft'
            raise
        except UploadUnconfirmed:
            state.ready=False;error='upload_failed'
            raise
        except TransportError:
            raise
        except Exception as exc:
            if isinstance(exc,(TimeoutError,asyncio.TimeoutError)):error='timeout'
            raise TransportError('verify delivery' if state.pending else 'transport unavailable') from None
        finally:
            if cancel.is_set():error='cancelled_locally'
            elif state.pending and not ok:error='verify_delivery'
            # Keep the original turn slot until the X11 worker has stopped.
            # Never return a recovered answer to a disconnected client.
            settled = None
            try:
                if type(self) is Desktop and cancel.is_set() and not ok:
                    # delivery() can cancel anext while this cleanup is already
                    # running. Join the one cleanup task before releasing the slot.
                    cleanup = asyncio.create_task(self.settle_cancel(prompt, tag, observe))
                    try:
                        with suppress(Exception):
                            settled = await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        with suppress(Exception):
                            settled = await cleanup
                        raise
            finally:
                perf.finish(self, ok or settled is not None, error)
                if settled:
                    self.settled = (tag, settled)
    return turn


class Desktop:
    def __init__(self,url_hash):self.url_hash=url_hash
    def x(self,*args):
        # The CLI defaults to human typing delays, even for one shortcut.
        # Never combine clipboard operations: observe ownership between them.
        if args[0]=='key':args=('key','--delay','2',*args[1:])
        elif args[-2:]==('click','1'):args=(*args[:-1],'--delay','8','1')
        return subprocess.check_output(['xdotool',*args],stderr=subprocess.DEVNULL,timeout=4).decode().strip()
    def guard(self):
        require(self.x('getactivewindow')==self.win and self.x('getactivewindow','getwindowname')=='Dot - Google Chrome','Dot not focused')
    def put(self,v):
        subprocess.run(['xclip','-selection','clipboard'],input=v.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=3)
        # Wait for actual clipboard ownership, not a fixed delay per operation.
        for delay in (0,.02,.04,.08,.14):
            if delay:sleep(delay)
            if self.get()==v.strip():return
        raise TransportError('clipboard conflict')
    def raw_clipboard(self):
        return subprocess.check_output(['xclip','-selection','clipboard','-o'],stderr=subprocess.DEVNULL,timeout=4).decode()
    def get(self):return self.raw_clipboard().strip()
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
            for delay in (.012,.20,.40,.69):
                sleep(delay);self.guard();self.x('key','ctrl+c')
                for probe in (.01,.02,.025,.03,.04):
                    sleep(probe);url=self.get()
                    if url.startswith('https://chatgpt.com/dots/'):
                        return hashlib.sha256(url.encode()).hexdigest()
            raise TransportError('not Dot')
        finally:
            self.guard();self.x('key','Escape');self.guard()
    _paste_owner = None
    @staticmethod
    def _clipboard_owner():
        # Read X11 ownership without replacing a pending paste with a probe.
        import ctypes as c
        try:
            x=c.CDLL('libX11.so.6')
            x.XOpenDisplay.argtypes=[c.c_char_p];x.XOpenDisplay.restype=c.c_void_p
            x.XInternAtom.argtypes=[c.c_void_p,c.c_char_p,c.c_int];x.XInternAtom.restype=c.c_ulong
            x.XGetSelectionOwner.argtypes=[c.c_void_p,c.c_ulong];x.XGetSelectionOwner.restype=c.c_ulong
            x.XCloseDisplay.argtypes=[c.c_void_p]
            display=x.XOpenDisplay(None)
            require(bool(display),'X11 display unavailable')
            try:
                return x.XGetSelectionOwner(display,x.XInternAtom(display,b'CLIPBOARD',0))
            finally:x.XCloseDisplay(display)
        except (AttributeError,OSError) as exc:
            raise TransportError('clipboard owner unavailable') from exc
    def selected(self, *, keep=False):
        owner=self._paste_owner
        token=None
        if owner is None:
            token=secrets.token_hex(16);self.put(token)
        else:
            require(owner and self._clipboard_owner()==owner,'clipboard owner changed')
        self.guard();self.x('key','ctrl+a');sleep(.035);self.guard();self.x('key','ctrl+c')
        try:
            # Probe early, but retain the full timeout for a slow X11 owner.
            for delay in (.025,.04,.08,.14,.24,.36,.51):
                sleep(delay);self.guard()
                if owner is not None:
                    current=self._clipboard_owner()
                    if not current or current==owner:continue
                    value=self.get()
                    require(self._clipboard_owner()==current,'unstable clipboard')
                    self._paste_owner=None
                    return value
                value=self.get()
                if value!=token:return value
            require(owner is None,'paste not acknowledged; inspect before retry')
            return ''
        finally:
            self.guard()
            if not keep:self.x('key','Right')
    @staticmethod
    def owns(actual,wanted):return bool(wanted) and actual==wanted
    def send(self,prompt):
        require(self.locate()==self.url_hash,'wrong Dot tab');self.click_area(0);sleep(.18);self.guard()
        if self.selected():
            # Chrome can still be moving focus from the transcript. Recheck
            # before touching the composer; never clear or replace its text.
            require(self.locate()==self.url_hash,'wrong Dot tab')
            self.click_area(0);sleep(.35);self.guard()
            if self.selected():raise DraftRefusal()
        self.guard()
        for start in range(0,len(prompt),2500):
            if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before paste')
            require(self.locate()==self.url_hash,'wrong Dot tab before paste')
            self.click_area(0);self.guard();self.x('key','ctrl+End');self.guard()
            chunk=prompt[start:start+2500];self.put(chunk)
            self._paste_owner=self._clipboard_owner()
            require(self._paste_owner,'clipboard unavailable')
            require(self.get()==chunk.strip(),'clipboard conflict');self.guard();self.x('key','ctrl+v')
            self.pasted = start + len(chunk)
            # X11 alone has no DOM acknowledgement, unlike Browser and Accessible.
            if start+2500<len(prompt):
                # Keep the paste below the browser's attachment threshold.
                # Wait for the exact prefix instead of sleeping per chunk.
                expected=prompt[:self.pasted].strip()
                for delay in (.025,.15,.35,.65,1):
                    sleep(delay)
                    copied=self.selected()
                    if self.owns(copied,expected):break
                    require(expected.startswith(copied),'partial paste mismatch')
                else:raise TransportError('partial paste not confirmed')
        # A verified complete paste can proceed immediately. Never repaste
        # or submit a partial draft; slower owners still get the old budget.
        for delay in (.08,.15,.22):
            sleep(delay)
            copied=self.selected()
            if self.owns(copied,prompt):break
            require(prompt.startswith(copied),'draft mismatch; inspect before retry')
        else:raise TransportError('draft mismatch; inspect before retry')
        require(self.locate()==self.url_hash,'wrong Dot tab before submit')
        self.click_area(0);self.guard()
        require(self.owns(self.selected(),prompt),'draft changed')
        self.guard()
        if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before submit')
        perf.sending(self);self.before_return=True;self.guard()
        if getattr(self,'cancel',None):require(not self.cancel.is_set(),'cancelled before submit')
        self.before_return=False  # a failed Return is ambiguous from here on
        self.x('key','Return');self.submitted_at=time.monotonic();self.put(' ')
    recovery_reads = 30

    def withdraw(self, expected):
        require(self.locate()==self.url_hash,'wrong Dot tab before withdrawal')
        self.click_area(0);sleep(.14)
        # Never discard a pre-existing, edited or unacknowledged draft.
        require(expected.strip() and self.selected(keep=True)==expected.strip()
                and self.raw_clipboard()==expected,'draft changed')
        self.guard();self.x('key','BackSpace')
        require(not self.selected(),'withdrawal not confirmed')

    async def settle_cancel(self, prompt, tag, observe=None):
        state=perf.stats(self)
        if (not state.pending or self.before_return) and self.submitted_at is None:
            if self.pasted:
                await self._run(self.withdraw,prompt[:self.pasted])
            return 'unsent'
        if not state.pending or self.submitted_at is None or state.mismatch:
            return None
        # Only the submitter can reconcile its own live send. After a
        # crash or a failed Return, the independent fence stays in place.
        if state.marker and (state.marker.is_symlink() or not state.marker.is_file()
                or state.marker.with_name('transport-target').read_text()!=state.target):
            return None
        # The request owner must quarantine the observed source and resolve
        # any ERROR before finish() can remove the independent delivery fence.
        if observe is None:return None
        for attempt in range(self.recovery_reads):
            if attempt:await asyncio.sleep(1)
            value,terminal=frame(await self._run(self.read),tag,observe=observe)
            if terminal:
                helper,sep,answer=value.partition('|')
                require(sep and answer.strip() and re.fullmatch(r'[A-Za-z0-9_./:-]{1,120}',helper),'invalid reply')
                require(await self._run(self.locate)==self.url_hash,'wrong Dot tab after read')
                if not observe(value,settling=True):return None
                return 'failed'  # remote finished, client delivery failed
        return None

    def read_tail(self):
        # Dedicated 1600x1000 layout only. Drag from the existing blank
        # transcript gutter, never from a message or the input controls.
        require(self.locate()==self.url_hash,'wrong Dot tab before read')
        require(self.layout()==(('715','963'),('475','820')),'window geometry changed')
        self.click_area(1);sleep(.12);self.guard()
        self.x('mousemove','--window',self.win,'475','770','mousedown','1',
               'mousemove','--window',self.win,'1350','920','mouseup','1')
        try:
            sleep(.09);token=secrets.token_hex(16);self.put(token);self.guard()
            self.x('key','ctrl+c')
            for delay in (.07,.12,.25,.5):
                sleep(delay);self.guard();value=self.get()
                if value!=token:return value
            return ''
        finally:
            self.guard();self.x('key','Right');self.x('key','Escape');self.put(' ')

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
    async def _run(self,fn,*args,interrupted=None):
        task=asyncio.create_task(asyncio.to_thread(fn,*args))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            self.cancel.set()
            result,=await asyncio.gather(task,return_exceptions=True)
            # A cancelled full read can still have finished in the worker.
            # Observe on the event-loop thread, never emit its result.
            if interrupted is not None and isinstance(result,str):interrupted(result)
            raise
    @exclusive
    async def turn(self,prompt,tag,cancel,*,observe=None):
        self.cancel=cancel
        await self._run(self.send,prompt)
        deadline=time.monotonic()+120
        retries=3
        greeting=prompt.startswith('Dot: reply directly to this standalone greeting:')
        preview=(os.environ.get('DOT_HERMES_FAST')=='1' and
                 getattr(self,'points',None)==(('715','963'),('475','820')))
        fallback=time.monotonic()+(5 if greeting else 12)
        while time.monotonic()<deadline:
            require(not cancel.is_set(),'cancelled locally')
            try:
                # A visible delimiter is only a wake-up hint. Require the
                # original full-page uniqueness and frame checks before use.
                if preview and time.monotonic()<fallback:
                    tail=await self._run(self.read_tail)
                    if '|E'+tag not in tail and (greeting or 'B'+tag+'|' not in tail):
                        await asyncio.sleep(.25 if greeting else .65)
                        continue
                page=await self._run(self.read,interrupted=lambda value:frame(value,tag,observe=observe))
                fallback=time.monotonic()+6
            except (subprocess.TimeoutExpired,subprocess.CalledProcessError,TransportError,UnicodeDecodeError) as exc:
                # A busy X server may temporarily lose a clipboard read. Retry
                # only the read (which revalidates the pin), never submission.
                self.read_fault = 'read-io'
                if isinstance(exc,TransportError):
                    self.read_fault = 'pin-or-focus' if str(exc) not in ('clipboard conflict','not Dot') else 'clipboard'
                if not retries:raise
                if isinstance(exc,TransportError):
                    if str(exc) not in ('clipboard conflict','not Dot'):raise
                elif not isinstance(exc,UnicodeDecodeError):
                    cmd=exc.cmd if isinstance(exc.cmd,str) else exc.cmd[0]
                    if cmd not in ('xclip','xdotool'):raise
                retries-=1
                await asyncio.sleep(.2)
                continue
            try:
                text,self.terminal=frame(page,tag,observe=observe)
            except TransportError:
                self.read_fault='ambiguous-frame'
                raise
            # Direct greetings are validated only as a complete frame. Don't
            # expose transient UI suffixes as an irreversible stream prefix.
            if text is not None and (not greeting or self.terminal):
                preview=False
                yield text
            if self.terminal:return
            # Repeated full-page copies can starve the renderer in long chats.
            await asyncio.sleep(.12 if text else (.35 if greeting else 1.1))
        raise TransportError('reply timeout; verify Dot before resuming')


class Browser:
    """Dedicated local browser; reuse the page, never a draft or an observer."""
    supports_images=True
    edit_selector='[contenteditable=true]:visible,textarea:visible'
    send_selector='button[data-testid=send-button]:visible,button[aria-label="Send prompt"]:visible,button[aria-label="Send"]:visible'
    # Check before scrolling/arming delivery, then again in the click task.
    # A unique Send, even a direct sibling, does not identify a composer.
    owns_send='''(edit,button,scope)=>{
        const root=edit.closest(scope);
        if(button.closest(scope)!==root || button.form!==edit.closest('form') ||
           edit.contains(button) || button.contains(edit))return false;
        const boundary='[data-composer-footer-responsive],[data-composer-rows]';
        const footer=edit.closest(boundary);
        if(button.closest(boundary)!==footer)return false;
        if(!footer)return !!root;
        if(!footer.matches('div[data-composer-footer-responsive][data-composer-rows]') ||
           !edit.matches('div[contenteditable=true][role=textbox][data-composer-markdown]') || !edit.isContentEditable ||
           !button.matches('button[type=button][aria-label="Send"]'))return false;
        // Dot also renders a markerless Dictate/Send pair. Require its exact
        // structure in addition to the shared owner and final hit-test.
        if(!button.hasAttribute('data-composer-primary-action')){
            const controls=button.closest('[data-composer-trailing-controls]');
            const actions=controls?.querySelectorAll('button');
            if(!root || !root.matches('div[data-composer-body]') || !root.contains(footer) ||
               !edit.closest('[data-composer-input][data-composer-layout] [data-composer-input-layout]') ||
               !button.matches('[data-state=closed]') || button.querySelectorAll('svg').length!==1 ||
               footer.querySelector('[data-composer-primary-action]') ||
               footer.querySelectorAll('button[aria-label="Send"]').length!==1 ||
               actions?.length!==2 || !actions[0].matches('button[aria-label="Dictate"]') ||
               actions[1]!==button)return false;
        }
        const excluded='article,[role=article],[data-message-id],dialog,[role=dialog],nav,aside';
        if(edit.closest(excluded) || button.closest(excluded) || footer.querySelector(excluded) ||
           footer.matches('[role=main],[role=document],[id=app],[id=root]'))return false;
        const owns=(selector,node,other)=>{
            const branches=footer.querySelectorAll(selector);
            return branches.length===1 && branches[0]!==node && branches[0].contains(node) && !branches[0].contains(other);
        };
        return owns('[data-composer-input]',edit,button) && owns('[data-composer-trailing-controls]',button,edit);
    }'''
    page: Any
    url: str
    bound_page=None
    binding_root=None
    fresh=False
    _reader: Any=None

    _prior: Any=None
    existing_pin: Any=None
    boundary: Any=None
    attach_path: Any=None
    lease: Any=None
    recovery: Any=None
    peer: Any=None
    closing=False

    async def start(self,state):
        from playwright.async_api import async_playwright
        self.driver=await async_playwright().start()
        try:
            if self.attach_path is not None:
                if __package__:
                    from . import browser_attach
                else:
                    import browser_attach
                self.lease=browser_attach.Lease(self.attach_path)
                self._external=(browser_attach,state)
                await browser_attach.connect(self,state,binding)
                return
            if sys.platform=='darwin':
                await self._start_darwin(state)
            elif sys.platform=='win32':
                from windows.chrome_launch import launch_persistent
                self.context=await launch_persistent(self.driver,state)
            else:
                self.context=await self.driver.chromium.launch_persistent_context(str(state/'browser'),headless=False,
                    channel='chrome',args=['--disable-background-networking','--disable-background-timer-throttling',
                                           '--disable-renderer-backgrounding','--disable-backgrounding-occluded-windows'])
            await binding.connect(self,state)
        except BaseException:
            await self.close()
            raise

    async def _start_darwin(self,state):
        from pathlib import Path
        if __package__:
            from . import browser_attach
        else:
            import browser_attach
        from macos.chrome import executable
        from macos.keychain import ensure_login
        ensure_login()
        profile=Path(state)/'browser'
        profile.mkdir(mode=0o700, exist_ok=True)
        from macos.paths import private_dir
        if private_dir(profile) != profile:
            raise RuntimeError('Non-canonical Chrome profile')
        portfile=profile/'DevToolsActivePort'
        if portfile.is_symlink():
            raise RuntimeError('Unsafe Chrome port file')
        before=portfile.read_bytes() if portfile.exists() else None
        self.chrome=subprocess.Popen([str(executable()), f'--user-data-dir={profile}',
            '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
            '--no-first-run', '--no-default-browser-check',
            '--disable-background-networking', 'about:blank'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            if portfile.exists() and portfile.stat().st_size and portfile.read_bytes()!=before:
                break
            if self.chrome.poll() is not None:
                raise RuntimeError('Chrome closed')
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError('Chrome debugging listener missing')
        self.lease=browser_attach.Lease(profile.resolve())
        endpoint=None
        for _ in range(40):
            try:
                endpoint=self.lease.endpoint()
                break
            except ValueError:
                await asyncio.sleep(0.1)
        if endpoint is None or self.lease.identity[0] != self.chrome.pid or self.chrome.poll() is not None:
            raise RuntimeError('Chrome ownership unconfirmed')
        self.peer=await self.driver.chromium.connect_over_cdp(endpoint, timeout=8000)
        if self.lease.endpoint()!=endpoint or len(self.peer.contexts)!=1:
            raise RuntimeError('Chrome ownership changed')
        self.context=self.peer.contexts[0]
        self._external=(browser_attach,state)
        self.peer.once('disconnected', self.lost_peer)

    async def close(self):
        try:
            self.closing=True
            if self.recovery is not None:
                self.recovery.cancel()
                await asyncio.gather(self.recovery,return_exceptions=True)
            if self.attach_path is None and hasattr(self,'context'):await self.context.close()
        finally:
            try:await self.driver.stop()
            finally:
                if self.lease is not None:self.lease.close()
                chrome = getattr(self, 'chrome', None)
                if chrome is not None and chrome.poll() is None:
                    chrome.terminate()
                    try:
                        chrome.wait(timeout=8)
                    except Exception:
                        chrome.kill()
                        chrome.wait(timeout=4)

    def available(self):
        state=perf.stats(self)
        return state.ready is True and state.authorized is True and self.matches()

    def matches(self):
        if self.page.is_closed() or self.page.url!=self.url or not binding.allowed(self.url):return False
        if self.bound_page is not None:
            if self.page is not self.bound_page or binding.unique(self.context) is not self.page:return False
            if self.binding_root and binding.saved(self.binding_root)[0]!=self.url:return False
        return True

    def lost_peer(self,peer):
        if self.closing or self.peer is not peer:return
        state=perf.stats(self)
        state.browser=state.ready=False;state.error='browser_offline'
        if self.recovery is None or self.recovery.done():
            module,root=self._external
            self.recovery=asyncio.create_task(module.recover(self,root,binding,perf))

    async def probe(self):
        page=self.page;state=perf.stats(self)
        if self.peer is not None and not self.peer.is_connected():
            state.browser=state.ready=False;state.error='browser_offline'
            return
        state.browser=not page.is_closed()
        state.authorized=perf.UNKNOWN;state.ready=False
        if not state.browser:
            state.error='browser_offline';return
        login=page.locator('[data-testid=login-button]:visible,input[type=password]:visible')
        if page.url.startswith('https://chatgpt.com/auth/') or await login.count():
            state.authorized=False;state.error='login_required';return
        if not self.matches() or not await page.evaluate('a=>('+binding.CHECK+')(...a)',[self.url,self.bound_page is not None]):
            state.error='binding_or_focus';return
        edit=page.locator(self.edit_selector)
        if await edit.count()!=1:return
        if self.fresh and await page.evaluate(binding.HAS_HISTORY,binding.HISTORY):state.error='binding_or_focus';return
        # Discovery repeats this read-only probe until the binding is stable.
        # Batch independent renderer reads, not the submit/ownership checks.
        editable,empty,dirty,stopped,profile=await asyncio.gather(
            edit.is_editable(),edit.evaluate(binding.EMPTY),self.has_attachments(),
            page.locator('[data-testid=stop-button]:visible').count(),
            page.locator(':is('+binding.PROFILE+'):visible').count())
        if not editable or stopped or not self.matches():return
        if self.existing_pin and self.boundary is not None and not state.busy:
            if not await self.boundary.evaluate('x=>x.base()'):
                state.error='binding_or_focus';return
        if not empty or dirty:state.error='draft';return
        state.ready=True;state.warm=True
        if profile:state.authorized=True
        if state.error in ('browser_offline','binding_or_focus','draft','login_required'):state.error=None

    async def guard(self):
        page,peer,url=self.page,self.peer,self.url
        require(self.matches(),'wrong tab')
        require(await page.evaluate('a=>('+binding.CHECK+')(...a)',[url,self.bound_page is not None]),'Dot not ready')
        require(self.page is page and self.peer is peer and self.url==url and self.matches(),'binding changed during guard')

    async def has_attachments(self):
        from vision_ui import _CARD, _ROOT
        return await self.page.evaluate('''([root,card]) =>
            Array.from(document.querySelectorAll('textarea,[contenteditable=true]')).some(e=>(e.closest(root)??document).querySelector(card)) ||
            Array.from(document.querySelectorAll('input[type=file]')).some(e=>e.files.length) ||
            Array.from(document.querySelectorAll('[data-testid=remove-file],[data-testid=remove-attachment],button[aria-label="Remove file"],button[aria-label="Remove attachment"]')).some(e=>e.getClientRects().length)''',[_ROOT,_CARD])

    async def _open_reader(self,tag,recover=False,prompt=None):
        if recover and self.existing_pin:
            require(prompt and self.boundary is not None and
                    await self.boundary.evaluate('x=>x.error()')==0,'verify delivery')
        timing=perf.stats(self).active
        if timing and recover:timing.dom.clear()  # new arm time cannot describe the original click
        self._reader=await self.page.evaluate_handle(browser_timing.READER,
            ['B'+tag+'|','|E'+tag,self.url,self.bound_page is not None,recover,bool(timing and timing.benchmark),self.boundary,prompt if self.boundary else None])

    async def _close_reader(self):
        reader,self._reader=self._reader,None
        if reader is not None:
            # Navigation may already have destroyed this execution context.
            with suppress(Exception):await asyncio.wait_for(reader.evaluate('r=>r.close()'),1)
            with suppress(Exception):await asyncio.wait_for(reader.dispose(),1)

    async def wait_change(self,tag,previous,remaining):
        if self._reader is None:await self._open_reader(tag,True)
        result=await self._reader.evaluate('(r,a)=>r.next(a)',[previous,int(min(remaining,1)*1000)])
        if result is None and self.existing_pin and self.boundary is not None:
            # Fixed numeric guard only. No user text, IDs, URL or JS exceptions.
            with suppress(Exception):
                code=await self.boundary.evaluate('x=>x.error()')
                if type(code) is int and 0<=code<=13:
                    __import__('logging').warning('Existing Dot reader stopped (guard %d)',code)
        timing=perf.stats(self).active
        if timing and timing.benchmark and isinstance(result,dict):
            timing.dom={k:v for k,v in result['ms'].items() if k in ('dom_first','dom_last','dom_terminal','dom_hold')
                        and type(v) in (float,int) and 0<=v<10**9}
            return result['value']
        return result

    async def _submit(self,prompt,images,cancel,tag):
        timing=perf.stats(self).active
        start=time.monotonic()
        from vision_ui import _ROOT, _CARD, _STATE
        page,peer,url,bound=self.page,self.peer,self.url,self.bound_page
        def pinned_target():
            # The foreground-only path has no stored pin. Its focus/URL guard
            # still runs in the same renderer task as each mutation.
            require(self.page is page and self.peer is peer and self.url==url and self.bound_page is bound
                    and (bound is None or self.matches()),'composer target changed')
            require(not cancel.is_set(),'cancelled before submit')
        require(not self.existing_pin or (self.boundary is not None and perf.stats(self).marker is not None),'unbound history')
        edit=page.locator(self.edit_selector)
        # A transient context loss is retryable only before touching the composer.
        composer=None
        for attempt in range(2):
            try:
                await self.guard()
                count,dirty,stale=await asyncio.gather(edit.count(),self.has_attachments(),
                    page.evaluate('mark=>document.body.textContent.includes(mark)','B'+tag+'|'))
                require(count==1,'ambiguous composer')
                require(not stale,'stale frame')
                if dirty:raise DraftRefusal()
                composer=await edit.element_handle(timeout=1500)
                if not await composer.evaluate(binding.EMPTY):raise DraftRefusal()
                require(not self.fresh or not await page.evaluate(binding.HAS_HISTORY,binding.HISTORY),'not a fresh Dot')
                break
            except TransportError:raise
            except Exception:
                if attempt or page.is_closed() or page.url!=self.url:raise
                await page.wait_for_load_state('domcontentloaded',timeout=2000)
        assert composer is not None
        await self.guard()
        require(not cancel.is_set(),'cancelled before fill')
        if timing:timing.values['preflight']=perf.ms(start,time.monotonic())
        start=time.monotonic()
        # Locator.fill can retarget another chat while waiting for actionability.
        # Pin the DOM node and check it in the same JS task as the mutation.
        lease=await composer.evaluate_handle(binding.DRAFT) if images else None
        try:
            pinned_target()
            filled=await page.evaluate('''([edit,prompt,url,bound,scope,card,remove,mark,history,lease,boundary])=>{
            const root=edit.closest(scope);
            const safe=()=>{
                const editors=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(e=>e.getClientRects().length);
                return (!boundary || boundary.base()) && ('''+binding.CHECK+''')(url,bound) && editors.length===1 && editors[0]===edit &&
                    edit.isConnected && edit.closest(scope)===root && !edit.matches(':disabled,[readonly],[aria-disabled=true]') &&
                    !(history && ('''+binding.HAS_HISTORY+''')(history)) &&
                    !(edit.closest(scope)??document).querySelector(card) && !document.body.textContent.includes(mark) &&
                    ![...document.querySelectorAll(remove)].some(e=>e.getClientRects().length) &&
                    ![...document.querySelectorAll('input[type=file]')].some(e=>e.files.length);
            };
            const empty=()=>('''+binding.EMPTY+''')(edit);
            if(!safe() || (lease && !root))return false;
            if(!empty())return 'refused';
            if(edit instanceof HTMLTextAreaElement){
                Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(edit,prompt);
                edit.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:prompt}));
            }else{
                edit.focus({preventScroll:true});
                if(!safe() || document.activeElement!==edit || !edit.isContentEditable)return false;
                if(!empty())return 'refused';
                const range=document.createRange(); range.selectNodeContents(edit);
                const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
                if(!safe() || document.activeElement!==edit || selection.rangeCount===0 ||
                   (selection.anchorNode && !edit.contains(selection.anchorNode)) ||
                   (selection.focusNode && !edit.contains(selection.focusNode)) || !empty())return false;
                document.execCommand('insertText',false,prompt);
            }
            if(!safe() || (edit.value ?? edit.innerText)!==prompt)return false;
            if(lease && root && safe())lease.arm(prompt,
                ()=>safe() && !root.querySelector('[aria-busy=true],progress,[role=progressbar]'),empty);
            return true;
        }''',[composer,prompt,self.url,self.bound_page is not None,_ROOT,_CARD,binding.REMOVE,'B'+tag+'|',binding.HISTORY if self.fresh else None,lease,self.boundary])
            if timing:timing.values['fill']=perf.ms(start,time.monotonic())
            if filled=='refused':raise DraftRefusal()
            require(filled is True,'draft mismatch')
            pinned_target()
            if images:
                from vision_ui import PickerRefused, pinned
                await self.guard();pinned_target()
                try:
                    from vision import attach
                    with perf.stage('upload',self), pinned(lease):
                        from context_document import Document
                        if type(images) is Document:
                            await asyncio.wait_for(images.upload(page),30)
                        else:
                            await asyncio.wait_for(attach(page,images),30)
                except PickerRefused:
                    # A lost acknowledgement, changed draft, file handoff or
                    # send fence is never permission to clean up or retry.
                    await self.guard()
                    if (lease is not None and not cancel.is_set() and not perf.stats(self).pending and self.page is page and
                            await lease.evaluate('l=>l.withdraw?.()') is True):
                        raise DraftRefusal(rolled_back=True) from None
                    raise UploadUnconfirmed('image attachment failed') from None
                except Exception:raise UploadUnconfirmed('image attachment failed') from None
        finally:
            if lease is not None:
                with suppress(Exception):await lease.evaluate('l=>l.close?.()')
                with suppress(Exception):await lease.dispose()
        start=time.monotonic()
        submit=page.locator(self.send_selector)
        # Independent read-only checks share one wait. Pin/scroll only after
        # all pass; revalidate the same nodes atomically at the click below.
        _,editors,buttons=await asyncio.gather(self.guard(),edit.count(),submit.count())
        require(editors==buttons==1,'ambiguous composer or send button')
        require(not cancel.is_set(),'cancelled before submit')
        # Pin the elements: never let an auto-wait retarget a replacement button.
        button=await submit.element_handle(timeout=1500)
        # Long drafts can push the send button below the visible viewport.
        # Scroll the pinned node; the final hit-test still rejects overlays.
        owned=await button.evaluate('''(node,[edit,scope,prompt,url,bound])=>{
            if(!('''+binding.CHECK+''')(url,bound) || !edit.isConnected || !node.isConnected ||
               node.disabled || node.matches(':disabled') || node.closest('[aria-disabled=true]') ||
               (edit.value ?? edit.innerText)!==prompt || !('''+self.owns_send+''')(edit,node,scope))return false;
            const r=node.getBoundingClientRect();
            if(r.top<0 || r.bottom>innerHeight || r.left<0 || r.right>innerWidth)
                node.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
            return true;
        }''',[composer,_ROOT,prompt,self.url,self.bound_page is not None])
        require(owned,'submit guard failed')
        pinned_target()
        if timing or self.existing_pin:await self._open_reader(tag,prompt=prompt)
        await self.guard()
        require(not cancel.is_set(),'cancelled before submit')
        names=None
        if images:
            import vision
            validate=getattr(vision,'validate_images',None)
            from context_document import Document
            if type(images) is Document:
                images.validate()
                names=[images.name]
            elif validate:
                validate(images)
                names=[p['name'] for p in images]
        if timing:timing.values['send_guard']=perf.ms(start,time.monotonic())
        pinned_target()
        perf.sending(self)
        start=time.monotonic()
        # Re-read the exact cards and editor atomically with the click. A
        # chooser may clear FileList; confirmed cards must still be present.
        sent=await page.evaluate('''([button,edit,prompt,url,scope,card,names,bound,remove,mark,history,reader,boundary]) => {
            const only=(q,node)=>{
                const matches=[...document.querySelectorAll(q)].filter(e=>e.getClientRects().length);
                if(matches.length!==1 || matches[0]!==node || node.hasAttribute('form') ||
                   node.closest('[inert],[hidden],[aria-hidden=true],[aria-disabled=true]'))return false;
                for(let e=node;e;e=e.parentElement){
                    const css=getComputedStyle(e);
                    if(css.visibility!=='visible' || +css.opacity===0)return false;
                }
                return true;
            };
            if(!('''+binding.CHECK+''')(url,bound) || !edit.isConnected || (history && ('''+binding.HAS_HISTORY+''')(history)) ||
                !only('textarea,[contenteditable=true]',edit) || !only('button[data-testid=send-button],button[aria-label="Send prompt"],button[aria-label="Send"]',button) ||
                document.body.textContent.includes(mark) || edit.matches(':disabled,[readonly],[aria-readonly=true]') ||
                !button.isConnected || button.disabled || button.matches(':disabled') ||
                !button.getClientRects().length || !edit.getClientRects().length ||
                (edit.value ?? edit.innerText)!==prompt) return false;
            if(!('''+self.owns_send+''')(edit,button,scope))return false;
            const root=edit.closest(scope);
            const rect=button.getBoundingClientRect();
            if(!button.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2)))return false;
            if(names && (!root || !root.contains(button) ||
               (''' + _STATE + ''')({root,edit,url,scope,card,names})!=='confirmed')) return false;
            if(!names && ((root??document).querySelector(card) || [...document.querySelectorAll(remove)].some(e=>e.getClientRects().length) ||
               [...document.querySelectorAll('input[type=file]')].some(e=>e.files.length))) return false;
            if(boundary && !boundary.base())return false;
            if(reader)reader.arm();
            button.click();return true;
        }''',[button,composer,prompt,self.url,_ROOT,_CARD,names,self.bound_page is not None,binding.REMOVE,'B'+tag+'|',binding.HISTORY if self.fresh else None,self._reader,self.boundary])
        require(sent,'submit guard failed')
        pinned_target()
        self.fresh=False
        self.submitted_at=time.monotonic()
        if timing:timing.values['click_ack']=perf.ms(start,self.submitted_at)

    async def _boundary(self):
        if self.existing_pin or sys.platform != 'darwin' or self.binding_root is None:
            return None
        if __package__:
            from . import existing_browser
        else:
            import existing_browser
        saved = binding.private(self.binding_root / 'existing-boundary')
        require(saved is not None or self.fresh, 'missing existing history boundary')
        handle, stamp = await existing_browser.capture(self.page, fresh=self.fresh and saved is None)
        if saved is not None and stamp != saved:
            await handle.dispose()
            raise TransportError('existing history changed')
        return handle

    async def _remember_boundary(self, prompt, changed):
        if __package__:
            from . import existing_browser
        else:
            import existing_browser
        handle, stamp = await existing_browser.capture(self.page)
        try:
            # Both snapshots must still describe the very same completed pair.
            require(await self.page.evaluate("""([prior, current, prompt, frame]) => {
                const node = prior.reply(prompt);
                return !!node && node.innerText.includes(frame) && current.base();
            }""", [self._prior, handle, prompt, changed]), 'unrelated final reply')
            existing_browser.persist(self.binding_root, stamp)
        finally:
            await handle.dispose()

    @exclusive
    async def turn(self,prompt,tag,cancel,images=None,*,observe=None):
        page,peer,bound,url=self.page,self.peer,self.bound_page,self.url
        self._prior = await self._boundary()
        if self._prior is not None:self.boundary=self._prior
        try:
            require(self.page is page and self.peer is peer and self.bound_page is bound and self.url==url,
                    'binding changed during turn setup')
            async with aclosing(self._respond(prompt,tag,cancel,images,observe)) as source:
                async for value in source:yield value
        finally:
            try:await self._close_reader()
            finally:
                if self._prior is not None:
                    prior,self._prior,self.boundary=self._prior,None,None
                    await prior.dispose()

    async def _stop_own(self,cancel,tag,prompt,last):
        # Never use a global stop button. A click is not proof of settlement.
        if (not getattr(cancel,'dot_detached',False) or os.getenv('DOT_STOP_OWN_TURN')!='1'
                or getattr(cancel,'stop_attempted',False) or not last or not last.startswith('B'+tag+'|')
                or '|E'+tag in last or not self.existing_pin or self.boundary is None or not self.matches()):return
        cancel.stop_attempted=True
        with suppress(Exception):
            await asyncio.wait_for(self.boundary.evaluate("""(b,[url,prompt,last,end])=>{
                if(location.href!==url||!document.hasFocus())return false;
                const node=b.reply(prompt);
                if(!node||!node.innerText.includes(last)||node.innerText.includes(end))return false;
                const article=node.closest('article[data-dot-message=true]');
                const buttons=document.querySelectorAll('button[data-testid=stop-button]');
                if(!article||buttons.length!==1||buttons[0].closest('article')!==article)return false;
                const el=buttons[0],r=el.getBoundingClientRect();
                if(!r.width||!r.height||el.disabled||!el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))return false;
                for(let a=el;a;a=a.parentElement){
                    const css=getComputedStyle(a);
                    if(css.visibility!=='visible'||Number(css.opacity)<=0||a.hidden||a.inert||a.getAttribute('aria-hidden')==='true')return false;
                }
                el.click();return true;
            }""",[self.url,prompt,last,'|E'+tag]),.5)

    async def _respond(self,prompt,tag,cancel,images,observe=None):
        page,peer=self.page,self.peer
        try:
            # Do not schedule a new task between pinning and _submit: a CDP
            # reconnect could otherwise fill a replacement page at the same URL.
            async with asyncio.timeout(45):
                await self._submit(prompt,images,cancel,tag)
        except TransportError:
            raise  # A definitive guard refusal is not a lost acknowledgement.
        except Exception:
            # A lost click acknowledgement can still leave a confirmed reply.
            if not perf.stats(self).pending:raise
        started=time.monotonic()
        hard=started+(route_limit(getattr(cancel,'dot_route',None)) if self.submitted_at else 5)
        deadline=min(hard,started+180)
        longest=0
        last=None;recoveries=0
        while time.monotonic()<deadline:
            require(not cancel.is_set(),'cancelled locally')
            require(self.page is page and self.peer is peer and self.matches(),'wrong tab')
            if getattr(cancel,'dot_detached',False) and deadline-time.monotonic()>.5:
                await self._stop_own(cancel,tag,prompt,last)
            try:
                remaining=max(0,deadline-time.monotonic())
                changed=await asyncio.wait_for(self.wait_change(tag,last,remaining),min(3,remaining))
            except Exception:
                if recoveries or self.page is not page or self.peer is not peer or not self.matches():raise
                recoveries+=1
                async with asyncio.timeout(max(0,deadline-time.monotonic())):
                    await self._close_reader()
                    await self.page.wait_for_load_state('domcontentloaded',timeout=2000)
                    if self.existing_pin:
                        require(self.page is page and self.peer is peer and self.matches(),'changed tab')
                        await self._open_reader(tag,True,prompt)
                continue  # reattach only the reader to the same tagged response
            self.observed_at=time.monotonic()
            require(changed is not None and self.page is page and self.peer is peer and self.matches(),'changed tab or ambiguous response')
            if changed is False:continue
            last=changed
            text,self.terminal=frame(last,tag,observe=observe)
            if text and len(text)>longest:
                longest=len(text)
                deadline=extend_reply(deadline,hard,time.monotonic(),True)
            if self.terminal and self.existing_pin:
                if __package__:
                    from . import existing_browser
                else:
                    import existing_browser
                before=self.boundary
                try:
                    after,stamp=await existing_browser.advance(self.page,before,prompt,last)
                except ValueError:
                    raise TransportError('unconfirmed reply') from None
                require(self.matches(),'unconfirmed reply')
                existing_browser.persist(self.binding_root,stamp)
                self.boundary=after
                await before.dispose()
            if self.terminal and self._prior is not None:
                await self._remember_boundary(prompt,last)
            if self.terminal:self.fresh=False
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
    async def turn(self,prompt,tag,cancel,*,observe=None):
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
            start=time.monotonic()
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
                    timing.values['worker_prepare']=perf.ms(start,time.monotonic())
                    perf.sending(self);prepared=True
                    proc.stdin.write((json.dumps({'submit':tag})+'\n').encode())
                    await asyncio.wait_for(proc.stdin.drain(),2)
                elif kind=='submitted':
                    require((prepared or not persistent) and self.submitted_at is None,'invalid submit')
                    self.submitted_at=data['at']
                elif kind=='text':
                    require((not persistent or self.submitted_at is not None) and not self.terminal,'invalid observation')
                    self.observed_at=data.get('at',time.monotonic())
                    value,self.terminal=frame(data['value'],tag,observe=observe)
                    require(value is not None,'missing frame')
                    yield value
                elif kind=='done':
                    require(persistent and self.terminal,'missing terminal frame')
                    complete=True;return
                elif kind=='echo':
                    if timing.values['echo'] is None:timing.values['echo']=perf.ms(timing.start,time.monotonic())
                else:raise TransportError('worker failure')
        finally:
            if not complete:await self.close()