import unittest, json, io
import ntboot
from PIL import Image
from playwright.async_api import async_playwright
import binding071, server, vision070_ui as ui
from vision070_https import VisionError

PAGE = """<!doctype html><div data-composer-body>
<div data-composer-attachments-row></div><div data-composer-footer-responsive data-composer-rows>
<div contenteditable=true data-composer-markdown>fixture</div>
<button type=button aria-label="Add files and more">+</button><button type=button aria-label=Send>Send</button>
</div></div><input hidden type=file multiple data-role=file-input><script>
const row=document.querySelector('[data-composer-attachments-row]'),file=document.querySelector('input');
window.calls=0;window.sent=0;document.querySelector('[aria-label=Send]').onclick=()=>sent++;
document.querySelector('button').onclick=()=>{let b=document.createElement('button');b.dataset.listNavigationItem='';b.innerHTML='<div data-menu-row-content><span>Add photos and files</span></div>';b.onclick=()=>{b.remove();file.click()};document.body.appendChild(b)};
file.onchange=()=>{calls++;let f=file.files[0];file.value='';row.innerHTML='<div><button><img></button><span role=status></span><span role=progressbar aria-hidden=true></span><button></button></div>';
let [a,b]=row.querySelectorAll('button'),img=row.querySelector('img');a.ariaLabel=f.name;b.ariaLabel='Remove '+f.name;img.alt=f.name;img.src=URL.createObjectURL(f);setTimeout(()=>row.querySelectorAll('[role=status],[role=progressbar]').forEach(n=>n.remove()),100)};
</script>"""

class Delivery(unittest.IsolatedAsyncioTestCase):
    def test_native_markdown(self):
        data={'text':'**bold** and *italic*, `x_y` ~~scratch~~ _letter_\nfile_name'}
        wire=server.browser_json(data,exact_echo=True)
        self.assertEqual(json.loads(wire),data)
        self.assertNotRegex(wire, r'[*`~]|_letter_')
        self.assertIn('file_name',wire)
        self.assertEqual(server.browser_json(data,exact_echo=False),server.dump(data))

    def test_echo(self):
        value={'text':'B1="value"\nB2="B" \\"quoted\\" \\u0022 https://example.com'}
        wire=server.browser_json(value)
        self.assertEqual(json.loads(wire),value)
        self.assertEqual(wire.replace(r'\"','"').replace(r'\/','/'),wire)

    async def test_native(self):
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(**ntboot.launch_browser(),headless=True,args=['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
            try:
                page=await browser.new_page(offline=True)
                await page.set_content(PAGE)
                buf=io.BytesIO();Image.new('RGB',(90,90),'red').save(buf,'PNG')
                f=dict(name='proof.png',mimeType='image/png',buffer=buf.getvalue())
                edit=await page.query_selector('[contenteditable]')
                draft=await edit.evaluate_handle(binding071.DRAFT)
                await draft.evaluate("d=>d.arm('fixture',()=>true,()=>false)")
                await edit.evaluate("e=>{e.className='focus';e.dataset.emptyParagraph='false';e.dataset.placeholder='';e.firstChild.replaceWith(document.createTextNode('fixture'))}")
                self.assertFalse(await draft.evaluate('d=>d.withdraw()'))
                lease=draft
                with ui.pinned(lease):
                    await ui.upload(page,[f],lambda:None)
                    with self.assertRaises(VisionError):await ui.upload(page,[f],lambda:None)
                self.assertEqual(await page.evaluate('[calls,sent]'),[1,0])
                state=dict(scope=ui._ROOT,card=ui._CARD,names=[f['name']],url=page.url,root=await page.query_selector('[data-composer-body]'),edit=await page.query_selector('[contenteditable]'))
                self.assertEqual(await page.evaluate(ui._STATE,state),'confirmed')
                for mutation in ['img.alt="other"','img.closest("button").disabled=true','img.after(Object.assign(document.createElement("span"),{role:"progressbar",hidden:true}))']:
                    await page.evaluate('()=>{const img=document.querySelector("img");'+mutation+'}')
                    self.assertNotEqual(await page.evaluate(ui._STATE,state),'confirmed')
                    await page.evaluate('()=>{const img=document.querySelector("img");img.alt="proof.png";img.closest("button").disabled=false}')
                await page.evaluate("row.replaceChildren();calls=0")
                await edit.evaluate("e=>e.dispatchEvent(new InputEvent('input'))")
                with ui.pinned(lease),self.assertRaises(VisionError):await ui.upload(page,[f],lambda:None)
                lease=await edit.evaluate_handle(binding071.DRAFT)
                await lease.evaluate("d=>d.arm('fixture',()=>true,()=>false)")
                await page.evaluate("document.body.appendChild(file.cloneNode())")
                with ui.pinned(lease),self.assertRaises(VisionError):await ui.upload(page,[f],lambda:None)
                self.assertEqual(await page.evaluate('[calls,sent]'),[0,0])
            finally:await browser.close()
