"""Visible composer attachment flow. No navigation, submit, clipboard or page API.

Caller owns the exclusive page lock, pins the dedicated chat URL and checks
prompt, send control, cancellation and binding again immediately before send.
On any indeterminate result the caller must quarantine the draft, not retry it.
"""

import asyncio
from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar

from vision070_https import VisionError

TIMEOUT_MS = 15_000
_EDITOR = 'textarea:visible,[contenteditable=true]:visible'
_ROOT = ('form,[data-testid="composer"],[data-testid="composer-root"],'
         'div[data-composer-body],div[data-composer-footer-responsive][data-composer-rows]:not([data-composer-body] *)')
_CARD = ('[data-testid="composer-attachment"],[data-testid="attachment"],'
         '[data-testid="attachment-preview"],[data-testid="file-preview"],[data-attachment],[data-composer-attachments-row] > :is(div,span)')
_BUTTON = ('button[type=button]:is([data-testid="attach-button"],'
           '[data-testid="composer-attach-button"],[aria-label="Attach files"],'
           '[aria-label="Add files and more"],[aria-label="Upload files"],[aria-label="Прикрепить файлы"])')

# Read only the current composer, returning no draft text, DOM or conversation.
_STATE = """({root, edit, url, scope, card, names, picker, control, types, lease, nativePicker, proof}) => {
    function visible(el) {
        if (!el.getClientRects().length || el.offsetWidth < 1 || el.offsetHeight < 1) return false;
        for (let e = el; e; e = e.parentElement) {
            const css = getComputedStyle(e);
            if (css.visibility !== 'visible' || css.display === 'none' || +css.opacity === 0 ||
                e.hidden || e.inert || e.getAttribute('aria-hidden') === 'true') return false;
        }
        return true;
    }
    const editors = [...document.querySelectorAll('textarea,[contenteditable=true]')].filter(visible);
    if (location.href !== url || !edit.isConnected || edit.closest(scope) !== root ||
        editors.length !== 1 || editors[0] !== edit || edit.matches(':disabled,[readonly]')) return 'wrong';
    const files = [...root.querySelectorAll('input[type=file]')];
    if (nativePicker) {
        const native = document.querySelectorAll('input[type=file]');
        if (!lease || native.length !== 1 || native[0] !== picker || files.length ||
            !picker.matches('input[data-role=file-input]') || picker.form ||
            !edit.matches('[data-composer-markdown]') || !root.matches('[data-composer-body]')) return 'wrong';
        files.push(picker);
    }
    const cards = [...root.querySelectorAll(card)];
    const busy = '[aria-busy=true],[role=progressbar],progress,[data-state=uploading],[data-status=uploading]';
    const errors = '[role=alert],[data-state=error],[data-status=error],[data-status=failed],[aria-invalid=true]';
    if (root.matches(errors) || [...root.querySelectorAll(errors)].some(visible)) return 'error';
    if (root.matches(busy) || [...root.querySelectorAll(busy)].some(visible)) return 'waiting';
    if (!names) {
        if (lease && !(lease.canAttach ? lease.canAttach(edit) : lease.owns?.(edit))) return 'wrong';
        if (cards.length || files.some(f => f.files.length)) return 'dirty';
        if (control && (!visible(control) || !root.contains(control) ||
            control.matches(':disabled,[aria-disabled=true]'))) return 'wrong';
        if (picker && (files.length !== 1 || files[0] !== picker || picker.matches(':disabled') ||
            picker.webkitdirectory || (picker.form && !picker.form.contains(edit)))) return 'wrong';
        if (picker && picker.accept.trim()) {
            const accept = picker.accept.toLowerCase().split(',').map(s => s.trim());
            if (!types.every(([mime,ext]) => accept.some(a =>
                ['*/*',mime.split('/')[0]+'/*',mime,ext].includes(a) || (mime === 'image/jpeg' && a === '.jpeg'))))
                return 'wrong';
        }
        return 'clean';
    }
    const selected = files.flatMap(f => Array.from(f.files, file => file.name));
    if (selected.length && (selected.length !== names.length || selected.some((n,i) => n !== names[i])))
        return 'wrong';
    if (cards.length > names.length) return 'wrong';
    if (cards.length !== names.length) return 'waiting';
    for (let i=0; i<cards.length; ++i) {
        const c = cards[i];
        if (!visible(c)) return 'waiting';
        if (c.matches('[data-composer-attachments-row] > :is(div,span)')) {
            // Native progress is aria-hidden. A loaded local preview alone
            // is not proof: observe a complete progress cycle on this card.
            if (!root.matches('[data-composer-body]') || c.querySelector(errors)) return 'wrong';
            if (c.querySelector(busy+', [role=status]') || (proof && !proof.seen(c))) return 'waiting';
            const img=c.querySelector('img'), buttons=c.querySelectorAll('button');
            if (/^context-[a-f0-9]{12}[.]txt$/.test(names[i])) {
                if (c.innerText.startsWith('Uploading\\n')) return 'waiting';
                const remove = [...buttons].filter(b=>b.ariaLabel==='Remove '+names[i]);
                if (remove.length!==1 || buttons.length!==1 || remove[0].disabled ||
                    c.innerText.trim()!==names[i]) return 'wrong';
                continue;
            }
            if (!img || !img.complete || !img.naturalWidth || !visible(img)) return 'waiting';
            if (c.querySelectorAll('img').length!==1 || buttons.length!==2 ||
                !buttons[0].contains(img) || img.alt!==names[i] || buttons[0].ariaLabel!==names[i] ||
                buttons[1].ariaLabel!=='Remove '+names[i] || c.querySelector('button:disabled,[aria-disabled=true]')) return 'wrong';
            continue;
        }
        const states = [c.dataset.status, c.dataset.state].filter(Boolean);
        if (!states.length || !states.every(s => ['ready','complete','completed','uploaded','success'].includes(s)))
            return 'waiting';
        const labels = [c, ...c.querySelectorAll('img,[title],[aria-label]')].filter(visible)
            .flatMap(el => [el.title, el.alt, el.getAttribute('aria-label')]);
        const identities = new Set([...labels, ...c.innerText.split('\\n')]
            .filter(Boolean).map(s => s.trim()).filter(s => names.includes(s)));
        if (identities.size !== 1 || !identities.has(names[i])) return 'wrong';
    }
    return 'confirmed';
}"""


class PickerRefused(VisionError):
    """The picker refused this batch before any file handoff."""


_lease = ContextVar('composer_lease', default=None)


@contextmanager
def pinned(lease):
    # Carry the private JSHandle through either Vision or Batch.attach without
    # putting it in the uploaded payload. Recheck before selecting any files.
    token = _lease.set(lease)
    try:
        yield
    finally:
        _lease.reset(token)


def _require(condition):
    if not condition:
        raise VisionError('image attachment unconfirmed; do not submit')


async def _upload(page, payloads, check_access, stack, handoff):
    def track(handle):
        stack.push_async_callback(handle.dispose)
        return handle

    url = page.url
    edits = page.locator(_EDITOR)
    _require(await edits.count() == 1)
    edit = track(await edits.element_handle(timeout=TIMEOUT_MS))
    root = track(await edit.evaluate_handle('(edit, scope) => edit.closest(scope)', _ROOT)).as_element()
    _require(root is not None)
    state: dict = dict(root=root, edit=edit, url=url, scope=_ROOT, card=_CARD, lease=_lease.get())
    _require(await page.evaluate(_STATE, state) == 'clean')
    inputs = [track(el) for el in await root.query_selector_all('input[type=file]:visible')]
    chooser = None
    native = False
    if inputs:
        _require(len(inputs) == 1)
        picker = inputs[0]
    else:
        buttons = [track(el) for el in await root.query_selector_all(_BUTTON + ':visible')]
        _require(len(buttons) == 1 and page.url == url)
        _require(await page.evaluate(_STATE, {**state, 'control': buttons[0]}) == 'clean')
        native = await buttons[0].get_attribute('aria-label') == 'Add files and more'
        action = buttons[0]
        if native:
            _require(state['lease'] is not None)
            item = page.locator('button[data-list-navigation-item]').filter(
                has=page.get_by_text('Add photos and files', exact=True))
            _require(not await item.count())
            await action.click(timeout=TIMEOUT_MS)
            await item.wait_for(state='visible', timeout=2500)
            _require(await item.count() == 1 and await item.inner_text() == 'Add photos and files')
            _require(await item.evaluate("n=>!!n.querySelector('[data-menu-row-content]') && !n.closest('article,aside,nav,form,dialog')"))
            _require(await page.evaluate(_STATE, state) == 'clean')
            action = item
        async with page.expect_file_chooser(timeout=TIMEOUT_MS) as event:
            await action.click(timeout=TIMEOUT_MS)
        chooser = await event.value
        picker = track(chooser.element)
    _require(len(payloads) == 1 or await picker.evaluate('el => el.multiple'))
    types = [(p['mimeType'], '.' + p['name'].rsplit('.', 1)[1]) for p in payloads]
    controls = dict(nativePicker=native, picker=picker, types=types, control=None if chooser else picker)
    _require(await page.evaluate(_STATE, {**state, **controls}) == 'clean')
    _require(page.url == url)
    if native:
        proof = track(await root.evaluate_handle("""r=>{
            const seen=new WeakSet(), observer=new MutationObserver(()=>{
                for(const c of r.querySelectorAll('[data-composer-attachments-row] > :is(div,span)')) {
                    if (c.matches('span') && c.innerText.startsWith('Uploading\\ncontext-') &&
                        c.querySelector('button[aria-label^="Remove context-"]')) seen.add(c);
                    if (c.querySelector('[role=status]') && c.querySelector('[role=progressbar]')) seen.add(c);
                }
            });
            observer.observe(r,{childList:true,subtree:true});
            return {seen:c=>seen.has(c), close:()=>observer.disconnect()};
        }"""))
        stack.push_async_callback(proof.evaluate, 'p=>p.close()')
        state['proof'] = proof
    check_access()
    handoff.set()
    if chooser is not None:
        await chooser.set_files(payloads, timeout=TIMEOUT_MS)
    else:
        await picker.set_input_files(payloads, timeout=TIMEOUT_MS)
    state['names'] = [p['name'] for p in payloads]
    # FileList and a successful chooser alone do not prove an upload. Wait for
    # the exact ordered set of new visible, named, completed composer cards.
    result = await page.wait_for_function(
        's => { const result = (' + _STATE + ')(s); return result !== "waiting" && result; }',
        arg=state, timeout=TIMEOUT_MS)
    _require(await track(result).json_value() == 'confirmed')
    _require(await page.evaluate(_STATE, state) == 'confirmed' and page.url == url)


async def upload(page, payloads, check_access):
    handoff = asyncio.Event()
    try:
        async with AsyncExitStack() as stack:
            await asyncio.wait_for(_upload(page, payloads, check_access, stack, handoff), timeout=TIMEOUT_MS / 1000)
    except VisionError as ex:
        if not handoff.is_set():
            raise PickerRefused(str(ex)) from None
        raise
    except Exception:
        # Playwright exceptions can include page text, URLs and upload details.
        raise VisionError('image attachment unconfirmed; do not submit') from None