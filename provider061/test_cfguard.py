"""Cloudflare cookie recovery stays offline and never signs the OpenAI session out."""
import os
import unittest

import cfguard


class FakePage:
    def __init__(self, title, after=None, url='https://chatgpt.com/auth/login'):
        self._title, self._after, self.url = title, after, url
        self.reloads, self.closed = 0, False

    def is_closed(self):
        return self.closed

    async def title(self):
        return self._title

    async def reload(self, **kwargs):
        self.reloads += 1
        if self._after is not None:
            self._title = self._after


class LatePage(FakePage):
    """Shows the wall only after a few polls, like a navigation still committing."""

    def __init__(self):
        super().__init__('Untitled')
        self.calls = 0

    async def title(self):
        self.calls += 1
        if self.reloads:
            return 'Dot'
        return 'Just a moment...' if self.calls >= 3 else 'Untitled'


class FakeContext:
    def __init__(self, pages, cookies):
        self.pages, self._cookies, self.cleared = pages, list(cookies), []

    async def cookies(self):
        return [dict(c) for c in self._cookies]

    async def clear_cookies(self, *, name=None, domain=None, path=None):
        self.cleared.append((name, domain))
        self._cookies = [c for c in self._cookies
                         if not (c['name'] == name and c['domain'] == domain)]


COOKIES = [
    {'name': 'cf_clearance', 'domain': '.chatgpt.com', 'path': '/'},
    {'name': '__cf_bm', 'domain': '.chatgpt.com', 'path': '/'},
    {'name': 'cf_chl_rc_ni', 'domain': 'chatgpt.com', 'path': '/'},
    {'name': '_cfuvid', 'domain': '.openai.com', 'path': '/'},
    {'name': 'cf_clearance', 'domain': '.cloudflare.com', 'path': '/'},
    {'name': '__Secure-next-auth.session-token.1', 'domain': '.chatgpt.com', 'path': '/'},
    {'name': 'oai-did', 'domain': '.chatgpt.com', 'path': '/'},
    {'name': 'cf_clearance', 'domain': 'example.org', 'path': '/'},
]


class Detection(unittest.TestCase):
    def test_names_domains_titles(self):
        for name in ('cf_clearance', '__cf_bm', 'cf_chl_2', 'cf_chl_rc_ni', '_cfuvid'):
            self.assertTrue(cfguard.cookie_name(name), name)
        for name in ('__Secure-next-auth.session-token.1', 'oai-did', '', None, 'my_cf_chl'):
            self.assertFalse(cfguard.cookie_name(name), name)
        for host in ('.chatgpt.com', 'chatgpt.com', 'auth.openai.com', '.cloudflare.com', 'CLOUDFLARE.com'):
            self.assertTrue(cfguard.cookie_domain(host), host)
        for host in ('example.org', 'chatgpt.com.evil', '', None, 'notopenai.com'):
            self.assertFalse(cfguard.cookie_domain(host), host)
        for title in ('Just a moment...', 'Just a moment... - Google Chrome', 'Attention Required! | Cloudflare',
                      'chatgpt.com - Loading https://chatgpt.com/'):
            self.assertTrue(cfguard.challenge_title(title), title)
        for title in ('Dot', 'ChatGPT', 'Dot - Google Chrome', '', None):
            self.assertFalse(cfguard.challenge_title(title), title)


class OfflineRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_clears_only_cloudflare_cookies(self):
        page = FakePage('Just a moment...', 'Dot')
        ctx = FakeContext([page], COOKIES)
        self.assertTrue(await cfguard.recover(ctx, wait=0.2, attempts=1))
        self.assertEqual((page.reloads, await page.title()), (1, 'Dot'))
        left = {(c['domain'], c['name']) for c in await ctx.cookies()}
        self.assertIn(('.chatgpt.com', '__Secure-next-auth.session-token.1'), left)
        self.assertIn(('.chatgpt.com', 'oai-did'), left)
        self.assertIn(('example.org', 'cf_clearance'), left)
        self.assertNotIn(('.chatgpt.com', 'cf_clearance'), left)
        self.assertNotIn(('.cloudflare.com', 'cf_clearance'), left)
        self.assertEqual(len(ctx.cleared), 5)

    async def test_no_challenge_is_noop(self):
        page = FakePage('Dot')
        ctx = FakeContext([page], COOKIES)
        self.assertTrue(await cfguard.recover(ctx, wait=0.2, attempts=2))
        self.assertEqual((page.reloads, ctx.cleared), (0, []))

    async def test_appear_window_catches_late_wall(self):
        page = LatePage()
        ctx = FakeContext([page], COOKIES)
        self.assertTrue(await cfguard.recover(ctx, appear=1.0, wait=0.2, attempts=1))
        self.assertEqual((page.reloads, await page.title()), (1, 'Dot'))
        self.assertEqual(len(ctx.cleared), 5)

    async def test_persistent_challenge_reports_failure(self):
        page = FakePage('Just a moment...', 'Just a moment...')
        ctx = FakeContext([page], COOKIES)
        self.assertFalse(await cfguard.recover(ctx, wait=0.05, attempts=2))
        self.assertEqual(page.reloads, 2)

    async def test_closed_page_is_ignored(self):
        page = FakePage('Just a moment...')
        page.closed = True
        ctx = FakeContext([page], COOKIES)
        self.assertTrue(await cfguard.recover(ctx, wait=0.05, attempts=1))
        self.assertEqual((page.reloads, ctx.cleared), (0, []))

    async def test_log_reports_cleared_count(self):
        messages = []
        page = FakePage('Just a moment...', 'Dot')
        ctx = FakeContext([page], COOKIES)
        self.assertTrue(await cfguard.recover(ctx, wait=0.2, attempts=1, log=messages.append))
        self.assertEqual(messages, ['cloudflare challenge: cleared 5 cookies'])


@unittest.skipUnless(os.getenv('DOT_TEST_LOCAL_CHROME') == '1', 'opt-in offline Chrome')
class LocalChrome(unittest.IsolatedAsyncioTestCase):
    async def test_real_context_roundtrip(self):
        import ntboot
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**ntboot.launch_browser(), headless=True,
                                               args=['--host-resolver-rules=MAP * ~NOTFOUND',
                                                     '--disable-background-networking'])
            try:
                ctx = await browser.new_context(service_workers='block')
                await ctx.add_cookies([
                    {'name': 'cf_clearance', 'value': 'stale', 'domain': '.chatgpt.com', 'path': '/', 'secure': True},
                    {'name': '__cf_bm', 'value': '1', 'domain': '.chatgpt.com', 'path': '/', 'secure': True},
                    {'name': '__Secure-next-auth.session-token.1', 'value': 'keep',
                     'domain': '.chatgpt.com', 'path': '/', 'secure': True},
                ])
                seen = []

                async def handler(route):
                    seen.append(1)
                    title = 'Just a moment...' if len(seen) == 1 else 'ChatGPT'
                    await route.fulfill(content_type='text/html', body=f'<title>{title}</title><p>fixture</p>')

                await ctx.route('https://chatgpt.com/**', handler)
                page = await ctx.new_page()
                await page.goto('https://chatgpt.com/auth/login')
                self.assertIn('Just a moment', await page.title())
                self.assertTrue(await cfguard.recover(ctx, wait=5.0, attempts=1))
                self.assertEqual(await page.title(), 'ChatGPT')
                names = {c['name'] for c in await ctx.cookies()}
                self.assertNotIn('cf_clearance', names)
                self.assertNotIn('__cf_bm', names)
                self.assertIn('__Secure-next-auth.session-token.1', names)
            finally:
                await browser.close()
