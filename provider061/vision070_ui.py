"""Visible composer attachment flow. No navigation, submit, clipboard or page API.

Caller owns the exclusive page lock, pins the dedicated chat URL and checks
prompt, send control, cancellation and binding again immediately before send.
On any indeterminate result the caller must quarantine the draft, not retry it.
"""

import asyncio
from contextlib import AsyncExitStack

from vision070_https import VisionError

TIMEOUT_MS = 15_000
_EDITOR = 'textarea:visible,[contenteditable=true]:visible'
_ROOT = 'form,[data-testid="composer"],[data-testid="composer-root"]'
_CARD = ('[data-testid="composer-attachment"],[data-testid="attachment"],'
         '[data-testid="attachment-preview"],[data-testid="file-preview"],[data-attachment]')
_BUTTON = ('button[type=button]:is([data-testid="attach-button"],'
           '[data-testid="composer-attach-button"],[aria-label="Attach files"],'
           '[aria-label="Upload files"],[aria-label="\u041f\u0440\u0438\u043a\u0440\u0435\u043f\u0438\u0442\u044c \u0444\u0430\u0439\u043b\u044b"])')

# Read only the current composer, returning no draft text, DOM or conversation.
_STATE = """({root, edit, url, scope, card, names, picker, control, types}) => {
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
    const cards = [...root.querySelectorAll(card)];
    const busy = '[aria-busy=true],[role=progressbar],progress,[data-state=uploading],[data-status=uploading]';
    const errors = '[role=alert],[data-state=error],[data-status=error],[data-status=failed],[aria-invalid=true]';
    if (root.matches(errors) || [...root.querySelectorAll(errors)].some(visible)) return 'error';
    if (root.matches(busy) || [...root.querySelectorAll(busy)].some(visible)) return 'waiting';
    if (!names) {
        if (cards.length || files.some(f => f.files.length)) return 'dirty';
        if (control && (!visible(control) || !root.contains(control) ||
            control.matches(':disabled,[aria-disabled=true]'))) return 'wrong';
        if (picker && (files.length !== 1 || files[0] !== picker || picker.matches(':disabled') ||
            picker.webkitdirectory || (picker.form && !picker.form.contains(edit)))) return 'wrong';
        if (picker && picker.accept.trim()) {
            const accept = picker.accept.toLowerCase().split(',').map(s => s.trim());
            if (!types.every(([mime,ext]) => accept.some(a =>
                ['*/*','image/*',mime,ext].includes(a) || (mime === 'image/jpeg' && a === '.jpeg'))))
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
        const states = [c.dataset.status, c.dataset.state].filter(Boolean);
        if (!states.length || !states.every(s => ['ready','complete','completed','uploaded','success'].includes(s)))
            return 'waiting';
        const labels = [c, ...c.querySelectorAll('img,[title],[aria-label]')].filter(visible)
            .flatMap(el => [el.title, el.alt, el.getAttribute('aria-label')]);
        if (![...labels, ...c.innerText.split('\\n')].some(s => s && s.trim() === names[i])) return 'wrong';
    }
    return 'confirmed';
}"""


def _require(condition):
    if not condition:
        raise VisionError('image attachment unconfirmed; do not submit')


async def _upload(page, payloads, check_access, stack):
    def track(handle):
        stack.push_async_callback(handle.dispose)
        return handle

    url = page.url
    edits = page.locator(_EDITOR)
    _require(await edits.count() == 1)
    edit = track(await edits.element_handle(timeout=TIMEOUT_MS))
    root = track(await edit.evaluate_handle('(edit, scope) => edit.closest(scope)', _ROOT)).as_element()
    _require(root is not None)
    state: dict = dict(root=root, edit=edit, url=url, scope=_ROOT, card=_CARD)
    _require(await page.evaluate(_STATE, state) == 'clean')
    inputs = [track(el) for el in await root.query_selector_all('input[type=file]:visible')]
    chooser = None
    if inputs:
        _require(len(inputs) == 1)
        picker = inputs[0]
    else:
        buttons = [track(el) for el in await root.query_selector_all(_BUTTON + ':visible')]
        _require(len(buttons) == 1 and page.url == url)
        _require(await page.evaluate(_STATE, {**state, 'control': buttons[0]}) == 'clean')
        async with page.expect_file_chooser(timeout=TIMEOUT_MS) as event:
            await buttons[0].click(timeout=TIMEOUT_MS)
        chooser = await event.value
        picker = track(chooser.element)
    _require(len(payloads) == 1 or await picker.evaluate('el => el.multiple'))
    types = [(p['mimeType'], '.' + p['name'].rsplit('.', 1)[1]) for p in payloads]
    controls = dict(picker=picker, types=types, control=None if chooser else picker)
    _require(await page.evaluate(_STATE, {**state, **controls}) == 'clean')
    _require(page.url == url)
    check_access()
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
    try:
        async with AsyncExitStack() as stack:
            await asyncio.wait_for(_upload(page, payloads, check_access, stack), timeout=TIMEOUT_MS / 1000)
    except VisionError:
        raise
    except Exception:
        # Playwright exceptions can include page text, URLs and upload details.
        raise VisionError('image attachment unconfirmed; do not submit') from None
