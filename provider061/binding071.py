"""Read-only discovery in Provider's own Chrome context. Never pick by focus."""
import asyncio
import hashlib
import os
import re
import socket
import stat
import sys
import tempfile
import time

DOT = re.compile(r'https://chatgpt\.com/dots/(?:[a-zA-Z0-9_-]{64}~[a-zA-Z0-9_-]{32}|[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)/?')
PROFILE = '[data-testid=profile-button],[data-testid=accounts-profile-button],button[aria-label="Open profile menu"][aria-haspopup=menu]'
LOGIN = '[data-testid=login-button],input[type=password]'
STOP = '[data-testid=stop-button],[data-testid=composer-stop-button]'
HISTORY = 'article,[role=article],[data-message-author-role],[data-message-id]'
# Treat only the exact, fixed onboarding transcript as empty. Re-evaluate
# synchronously at both fill and submit so a new message invalidates it.
HAS_HISTORY = r"""selector=>{
    const nodes=[...document.querySelectorAll(selector)];
    if (!nodes.length) return false;
    const text=["Dots is in preview and can make mistakes. Check key details before letting your dot take actions. Control which apps your dot can access proactively in settings.", "Hi! I'm your dot, an AI assistant. I can spot ways to help before you ask and learn to get work done your way.", "Want to give me a name?", "I’ll start looking for ways to help. Anything top of mind?"];
    const clean=e=>e.innerText.replace(/\s+/g,' ').trim();
    if (nodes.length!==7 || nodes.some(e=>e.hasAttribute('data-message-author-role')) ||
        !nodes[0].matches('div[data-content-search-unit-key][data-message-id]') || clean(nodes[0])!==text[0]) return true;
    for (let i=1;i<=3;i++) {
        const article=nodes[2*i-1], body=nodes[2*i];
        if (!article.matches('article[data-dot-message=true][data-message-id]') ||
            !body.matches('[data-markdown-copy-link-urls][data-message-id]') || !article.contains(body) ||
            clean(article)!=='dot '+text[i] || clean(body)!==text[i]) return true;
    }
    return false;
}"""
EMPTY = '''e=>{
    if(e instanceof HTMLTextAreaElement) return e.value==='';
    if(!e.isContentEditable || e.textContent || e.querySelector('[contenteditable=false]'))return false;
    // A single placeholder break inside an otherwise empty paragraph is not a draft.
    return !e.children.length || (e.children.length===1 && (e.firstElementChild.matches('br') ||
        (e.firstElementChild.matches('p,div') && (!e.firstElementChild.children.length ||
        (e.firstElementChild.children.length===1 && e.firstElementChild.firstElementChild.matches('br'))))));
}'''
REMOVE = ('[data-testid=remove-file],[data-testid=remove-attachment],'
          'button[aria-label="Remove file"],button[aria-label="Remove attachment"]')

# Private per-fill JSHandle. Only armed by a successful insertion into an
# empty pinned editor. No marker in the DOM, window or persistent storage.
DRAFT = '''edit=>({arm(prompt,safe,empty){
    let changed=false, lost=false;
    const invalidate=()=>{lost=changed=true;};
    // Native editor restyles and rewraps the inserted text. A visual
    // remount may allow attaching, never automatic deletion of a draft.
    const native=edit.matches('[data-composer-body] [data-composer-markdown][contenteditable=true]');
    const exact=()=>edit.isConnected && edit.isContentEditable && edit.innerText===prompt &&
        edit.textContent===prompt && !edit.querySelector(':not(p,span,div),[contenteditable],[hidden],[aria-hidden=true]');
    const observe=records=>{
        if(!records.length)return;
        changed=true;
        if(!native || !exact() || records.some(m=>m.type==='characterData' ||
            (m.type==='attributes' && !['class','data-placeholder','data-empty-paragraph'].includes(m.attributeName)) ||
            (m.type==='childList' && [...m.addedNodes,...m.removedNodes].some(n=>
                !['#text','SPAN','P','DIV'].includes(n.nodeName) || n.textContent!==prompt))))lost=true;
    };
    const observer=new MutationObserver(observe);
    observer.observe(edit,{attributes:true,childList:true,subtree:true,characterData:true});
    edit.addEventListener('beforeinput',invalidate,true);
    edit.addEventListener('input',invalidate,true);
    this.canAttach=node=>{
        observe(observer.takeRecords());
        if(!native)return this.owns(node);
        if(node!==edit || !exact() || !safe())lost=true;
        return !lost;
    };
    this.close=()=>{
        invalidate();
        observer.disconnect();
        edit.removeEventListener('beforeinput',invalidate,true);
        edit.removeEventListener('input',invalidate,true);
    };
    this.owns=node=>{
        observe(observer.takeRecords());
        if(node!==edit || changed ||
           !safe() || (edit.value ?? edit.innerText)!==prompt)changed=true;
        return !changed;
    };
    this.withdraw=()=>{
        if(!this.owns(edit))return false;
        const area=edit instanceof HTMLTextAreaElement;
        // Never discard widgets, hidden data, formatting or edited content.
        if(!area && (!edit.isContentEditable || edit.textContent!==prompt ||
           [...edit.querySelectorAll('*')].some(n=>!n.matches('p,div') || n.attributes.length)))return false;
        this.close();
        if(area)Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(edit,'');
        else edit.replaceChildren();
        edit.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'deleteContentBackward'}));
        return safe() && empty();
    };
}})'''

# Also used inside the synchronous fill/click and response observer. A background
# tab must have positive auth evidence; foreground alone never grants a binding.
CHECK = '''(url, bound, reading=false) => {
    const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
    const any=q=>[...document.querySelectorAll(q)].some(visible);
    if(location.href!==url || any('%s') || (!reading && any('%s'))) return false;
    if(bound) return any('%s');
    return document.hasFocus() && !document.hidden;
}''' % (LOGIN, STOP, PROFILE)


def test_origin():
    # Only the test runner can inject a loopback page, not inherited variables.
    return None


def allowed(url):
    if isinstance(url, str) and DOT.fullmatch(url):
        return True
    origin = test_origin()
    return origin is not None and url == origin


def digest(url):
    return hashlib.sha256(hashlib.sha256(url.encode()).hexdigest().encode()).hexdigest()


def private(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            info = os.fstat(f.fileno())
            if os.name == 'nt':
                from pathlib import Path as _Path
                from windows.win_os import private_ok
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024
                        or not private_ok(_Path(path).parent) or not private_ok(_Path(path))
                        or not os.path.samestat(info, _Path(path).lstat())):
                    raise ValueError('Unsafe binding file')
            elif (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077 or info.st_size > 1024):
                raise ValueError('Unsafe binding file')
            return f.read(1025).decode('ascii')
    except FileNotFoundError:
        return None


def saved(root):
    pin = private(root/'transport-target')
    url = private(root/'browser-target071')
    if pin is not None and not re.fullmatch('[a-f0-9]{64}', pin):
        raise ValueError('Invalid transport pin')
    if url is not None and (not allowed(url) or pin and digest(url) != pin):
        raise ValueError('Invalid browser binding')
    return url, pin


def remember(root, url):
    existing, pin = saved(root)
    if not allowed(url) or (pin and digest(url) != pin) or (existing and existing != url):
        raise ValueError('Wrong Dot parent')
    if existing is None:
        tmp = tempfile.NamedTemporaryFile(dir=root, delete=False)
        try:
            with tmp:
                tmp.write(url.encode('ascii'))
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, root/'browser-target071')
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def unique(context):
    origin = test_origin()
    prefix = origin if origin else 'https://chatgpt.com/dots/'
    pages = [p for p in context.pages if not p.is_closed() and (p.url == origin if origin else p.url.startswith(prefix))]
    return pages[0] if len(pages) == 1 and allowed(pages[0].url) else None


async def discover(driver, root, *, timeout=300, notify=None):
    from playwright.async_api import Error
    url, pin = saved(root)
    since = start = time.monotonic()
    expected=getattr(driver,'existing_pin',None)
    checkpoint=private(root/'existing-boundary')
    if checkpoint is not None and not expected:
        # A Darwin-owned Chrome restart keeps the boundary written by the
        # first pair. Attaching to someone else's browser still needs the
        # explicit existing-chat digest. Linux behavior is unchanged.
        owned = (sys.platform == 'darwin' and getattr(driver, 'chrome', None) is not None
                 and not getattr(driver, 'attach_path', None))
        if not owned:
            raise ValueError('This state requires explicit existing-chat mode')
    if expected:
        if (not getattr(driver,'attach_path',None) or not re.fullmatch('[a-f0-9]{64}',expected)
                or os.path.lexists(root/'verify-delivery') or (pin and pin!=expected)
                or (not checkpoint and (url or pin))):
            raise ValueError('Existing conversation needs a clean state or matching checkpoint')
        driver.boundary=None
        pin=expected
    driver.fresh = not pin
    guard = None
    if test_origin() is None:
        if __package__:
            from . import cfguard as guard
        else:
            import cfguard as guard
    checked = start - 2
    candidate = None
    while time.monotonic() - start < timeout:
        if not driver.context.pages:
            raise RuntimeError('Chrome closed')
        page = unique(driver.context)
        current = None
        if page and (not url or page.url == url) and (not pin or digest(page.url) == pin):
            driver.page, driver.url = page, page.url
            driver.bound_page = page
            try:
                await driver.probe()
                if driver.available() and page.url == driver.url and unique(driver.context) is page:
                    current = (page, driver.url)
            except Error:
                pass  # navigation during login, never mutate the page
        now = time.monotonic()
        if guard is not None and now >= checked:
            try:
                solved = await guard.recover(driver.context, wait=20.0, attempts=2)
            except Exception:
                solved = False
            checked = time.monotonic() + (2 if solved else 30)
        if current != candidate:
            candidate, since = current, now
        elif current and now - since >= 1:
            if expected:
                if page is None or page is not current[0]:raise ValueError('Lost Dot tab')
                if __package__:
                    from . import existing073
                else:
                    import existing073
                boundary,stamp=await existing073.capture(page)
                await asyncio.sleep(.35)
                if ((checkpoint is not None and checkpoint!=stamp) or unique(driver.context) is not page
                        or page.url!=current[1] or not await boundary.evaluate('x=>x.base()')):
                    raise ValueError('History drift; inspect thread before pairing')
                if checkpoint is None:existing073.persist(root,stamp)
                driver.boundary=boundary
            remember(root, current[1])
            driver.binding_root = root
            return
        if notify and (not url or now - start > 8):
            notify()
            notify = None
        await asyncio.sleep(.25)
    raise TimeoutError('Sign-in required: open only the dedicated Dot with an empty composer')


async def connect(driver, root):
    # The supervisor owns the display and viewer. Do not bind the API until it
    # has revoked access. The service/recovery path never requests a viewer.
    fd = os.environ.pop('DOT071_SIGNIN_FD', None)
    channel = socket.socket(fileno=int(fd)) if fd else None
    unattended = os.environ.pop('DOT071_RESTORE_ONLY', '') == '1'
    try:
        url, pin = saved(root)
        if unattended and not url:
            raise TimeoutError('No saved Dot')
        context = driver.context
        origin = test_origin()
        wanted = url or origin or 'https://chatgpt.com/'
        if not any((p.url == origin if origin else p.url.startswith('https://chatgpt.com/dots/')) for p in context.pages):
            page = next((p for p in context.pages if p.url == 'about:blank'), None) or await context.new_page()
            await page.goto(wanted, wait_until='commit', timeout=30000)

        def prompt():
            if channel:
                channel.sendall(b'L')
            else:
                print('Sign in and open only the ' + ('previously paired' if pin or url else 'fresh dedicated')
                      + ' Dot with an empty composer. Detection is automatic.', flush=True)

        limit = 40 if unattended else (25 if test_origin() else 940)
        await discover(driver, root, timeout=limit,
                       notify=None if unattended else prompt)
        if channel:
            channel.sendall(b'R')
            channel.setblocking(False)
            if await asyncio.wait_for(asyncio.get_running_loop().sock_recv(channel, 1), 15) != b'K':
                raise RuntimeError('Sign-in cancelled')
        await driver.probe()
        if not driver.available():
            raise RuntimeError('Binding changed')
    except TimeoutError:
        if channel:
            channel.sendall(b'X')
        raise
    finally:
        if channel:
            channel.close()