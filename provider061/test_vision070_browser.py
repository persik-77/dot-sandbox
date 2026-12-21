"""Run under the wave's heavy.lock. Ephemeral offline Chromium; no accounts or model."""

import asyncio
import ntboot
import io
import secrets
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import vision070 as vision
import vision070_ui as ui
from test_vision070 import uri


# No test answer is injected in the DOM. Only File objects enter the handler;
# Canvas reads a random 64-bit strip, the label pixels and the colored square.
PAGE = '''<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<section id="history"></section>
<form>
<textarea>Compare the attached markers.</textarea>
<button type="button" aria-label="Attach files" onclick="document.querySelector('input').click()">+</button>
<input type="file" multiple accept="image/*">
<div id="tray"></div>
<button data-testid="send-button">Send</button>
</form>
<script>
var files = document.querySelector('input'), form = document.querySelector('form');
var tray = document.querySelector('#tray');
window.changes = 0; window.sends = []; window.observed = []; window.mode = 'ok';
form.onsubmit = e => {
    e.preventDefault();
    sends.push([form.querySelector('textarea').value, observed]);
    tray.replaceChildren(); files.value=''; window.observed=[];
};
files.onchange = async () => {
    changes++;
    if (mode === 'absent') return;
    if (mode === 'navigate') location.hash = 'other';
    for (const file of files.files) {
        const chip = document.createElement('div');
        chip.dataset.testid = 'composer-attachment';
        chip.textContent = mode === 'wrong' ? 'unknown.png' : file.name;
        chip.dataset.status = 'uploading';
        if (mode === 'hidden') chip.style.opacity = 0;
        if (mode === 'outside') document.querySelector('#history').append(chip);
        else if (mode === 'reverse') tray.prepend(chip);
        else tray.append(chip);
        const bitmap = await createImageBitmap(file);
        const canvas = document.createElement('canvas');
        canvas.width = bitmap.width; canvas.height = bitmap.height;
        const ctx = canvas.getContext('2d'); ctx.drawImage(bitmap, 0, 0); bitmap.close();
        const pixel = (x,y) => Array.from(ctx.getImageData(x,y,1,1).data).slice(0,3);
        const bits = Array.from({length:64}, (_,i) => pixel(i*5+2,43)[0] < 128 ? '1' : '0').join('');
        const text = Array.from(ctx.getImageData(0,0,180,30).data).filter((_,i) => i%4===0);
        observed.push({bits, text, left:pixel(24,78), right:pixel(295,78), type:file.type});
        await new Promise(resolve => requestAnimationFrame(resolve));
        if (mode === 'partial' && observed.length === 2) chip.remove();
        if (mode === 'error') chip.dataset.status = 'error';
        else if (mode === 'unconfirmed') delete chip.dataset.status;
        else if (mode !== 'pending') chip.dataset.status = 'ready';
        if (mode === 'busy') form.setAttribute('aria-busy','true');
        if (mode === 'alert') tray.insertAdjacentHTML('beforeend', '<div role="alert">failed</div>');
        if (mode === 'duplicate') tray.append(chip.cloneNode(true));
    }
};
</script>'''


def marker(left, fmt):
    token = secrets.token_hex(8).upper()
    bits = f'{int(token, 16):064b}'
    img = Image.new('RGB', (320, 110), 'white')
    draw = ImageDraw.Draw(img)
    draw.text((6, 6), token, fill='black')
    for i, bit in enumerate(bits):
        if bit == '1':
            draw.rectangle((i * 5, 37, i * 5 + 4, 49), fill='black')
    pos = 12 if left else 283
    draw.rectangle((pos, 66, pos + 24, 90), fill='red' if left else 'blue')
    buf = io.BytesIO()
    img.save(buf, fmt, **{'WEBP': {'lossless': True}, 'JPEG': {'quality': 98}}.get(fmt, {}))
    text = list(img.crop((0, 0, 180, 30)).getchannel('R').tobytes())
    return uri(buf.getvalue(), 'image/' + fmt.lower()), token, bits, text


class LocalBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_browser(self):
        from playwright.async_api import async_playwright
        requests = []
        with tempfile.TemporaryDirectory() as home:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    headless=True, **ntboot.launch_browser(), env={'HOME': home, 'TMPDIR': home, 'PATH': '/usr/bin:/bin'},
                    args=['--disable-background-networking', '--disable-component-update',
                          '--host-resolver-rules=MAP * ~NOTFOUND', '--no-proxy-server'])
                try:
                    ctx = await browser.new_context(offline=True, service_workers='block', accept_downloads=False)
                    await ctx.route('**/*', lambda route: route.abort())
                    ctx.on('request', lambda request: requests.append(request.resource_type))
                    page = await ctx.new_page()
                    page.set_default_timeout(2500)
                    for formats in [('PNG',), ('PNG', 'WEBP'), ('JPEG',)]:
                        with self.subTest(formats=formats):
                            await self._positive(page, formats)
                    await self._negative(page)
                    self.assertEqual(requests, [])
                finally:
                    await browser.close()

    async def _positive(self, page, formats):
        await page.set_content(PAGE)
        if len(formats) > 1:
            await page.locator('input').evaluate('el => el.hidden = true')
        inputs = [marker(i == 0, fmt) for i, fmt in enumerate(formats)]
        payloads = await asyncio.to_thread(vision.prepare_images, [item[0] for item in inputs])
        prompt = await page.locator('textarea').input_value()
        for _, token, _, _ in inputs:
            self.assertNotIn(token, prompt + ''.join(p['name'] for p in payloads))
        self.assertIsNone(await vision.attach(page, payloads))
        self.assertEqual(await page.evaluate('sends.length'), 0)
        self.assertEqual(await page.locator('textarea').input_value(), prompt)
        received = await page.evaluate('observed')
        self.assertEqual(len(received), len(inputs))
        for i, image in enumerate(received):
            self.assertEqual(image['bits'], inputs[i][2])
            self.assertEqual(image['type'], payloads[i]['mimeType'])
            if formats[i] != 'JPEG':
                self.assertTrue(image['text'] == inputs[i][3])
            self.assertGreater(image['left'][0] if not i else image['right'][2], 235)
            self.assertLess(image['right' if i else 'left'][1], 20)
            self.assertGreater(min(image['left' if i else 'right']), 235)
        # Only the test submits, never attach(). The isolated form stores the
        # first observation through a text-only follow-up with no re-upload.
        await page.locator('button[data-testid=send-button]').click()
        await page.locator('textarea').fill('Which side was it on?')
        await page.locator('button[data-testid=send-button]').click()
        self.assertEqual(await page.evaluate('[changes,sends.length,sends[0][1].length,sends[1][1].length]'),
                         [1, 2, len(inputs), 0])
        self.assertEqual(await page.evaluate('sends[0][1][0].bits'), inputs[0][2])

    async def _negative(self, page):
        payloads = vision.prepare_images([marker(True, 'PNG')[0], marker(False, 'PNG')[0]])
        # Revocation after entry to attach, before the file input receives data.
        await page.set_content(PAGE)
        cache = vision.VisionCache('owner', 'dialog', lambda *_: True)
        with cache.active():
            scoped = vision.prepare_image(marker(True, 'PNG')[0])
            with patch.object(cache, 'check', side_effect=[None, vision.VisionError('access revoked')]):
                with self.assertRaisesRegex(vision.VisionError, 'access'):
                    await vision.attach(page, [scoped])
        self.assertEqual(await page.evaluate('[changes,sends.length]'), [0, 0])
        before = {
            'dirty': 'tray.innerHTML = `<span data-attachment>stale</span>`',
            'ambiguous': 'form.append(document.createElement("textarea"))',
            'single': 'files.multiple=false',
            'hidden-no-button': 'files.hidden=true; document.querySelector("button").remove()',
            'wrong-form': 'document.body.append(files)',
            'ambiguous-input': 'form.append(files.cloneNode(true))',
            'transparent-input': 'files.style.opacity=0; document.querySelector("button").remove()',
            'wrong-accept': 'files.accept="application/pdf"',
        }
        with patch.object(ui, 'TIMEOUT_MS', 450):
            for mode in (*before, 'absent', 'pending', 'hidden', 'outside', 'busy', 'alert',
                         'error', 'wrong', 'unconfirmed', 'partial', 'reverse', 'duplicate', 'navigate'):
                with self.subTest(mode=mode):
                    await page.set_content(PAGE)
                    await page.evaluate('value => window.mode = value', mode)
                    if mode in before:
                        await page.evaluate(before[mode])
                    with self.assertRaisesRegex(vision.VisionError, 'unconfirmed'):
                        await vision.attach(page, payloads)
                    self.assertEqual(await page.evaluate('sends.length'), 0)
                    self.assertEqual(await page.evaluate('changes'), 0 if mode in before else 1)
