"""Clear the Cloudflare Turnstile wall in Provider's own Chrome.

A dedicated profile can keep an invalid ``cf_clearance`` (issued for another
egress IP).  The managed challenge then never completes: the checkbox cycles
back to "Just a moment..." and ``binding071.discover`` times out.  Dropping
only the Cloudflare cookies and reloading lets Turnstile solve itself while the
OpenAI session cookies in the same profile stay intact.  No navigation, no
viewer, no profile reset.
"""
import asyncio
import time

# Anti-bot cookies seen on chatgpt.com, openai.com and cloudflare.com.
NAMES = ('cf_clearance', '__cf_bm', 'cf_chl_rc_ni', '_cfuvid')
PREFIXES = ('cf_chl',)
DOMAINS = ('chatgpt.com', 'openai.com', 'cloudflare.com')
# Cloudflare interstitial titles: the checkbox loop and its error fallback.
TITLES = ('Just a moment', 'Attention Required', 'Loading https://chatgpt.com')


def cookie_name(name):
    return isinstance(name, str) and (name in NAMES or name.startswith(PREFIXES))


def cookie_domain(domain):
    host = domain.lstrip('.').lower() if isinstance(domain, str) else ''
    return any(host == d or host.endswith('.' + d) for d in DOMAINS)


def challenge_title(title):
    return isinstance(title, str) and any(marker in title for marker in TITLES)


async def pages_in_challenge(context):
    found = []
    for page in list(context.pages):
        try:
            if page.is_closed():
                continue
            title = await page.title()
        except Exception:
            continue
        if challenge_title(title):
            found.append(page)
    return found


async def cloudflare_cookies(context):
    return [c for c in await context.cookies()
            if cookie_name(c.get('name')) and cookie_domain(c.get('domain', ''))]


async def clear_cookies(context):
    """Drop Cloudflare cookies only; the OpenAI session stays signed in."""
    removed = []
    for cookie in await context.cookies():
        name, domain = cookie.get('name'), cookie.get('domain', '')
        if not (cookie_name(name) and cookie_domain(domain)):
            continue
        await context.clear_cookies(name=name, domain=domain)
        removed.append(domain + ':' + name)
    return removed


async def recover(context, *, wait=20.0, attempts=2, appear=0.0, log=None):
    """Return True when no Cloudflare interstitial remains.

    ``appear`` optionally waits that long for an interstitial to show up
    (after a navigation that only committed).  Each attempt deletes the
    Cloudflare cookies, reloads the challenged tabs and waits up to ``wait``
    seconds for Turnstile to solve itself.
    """
    deadline = time.monotonic() + appear
    while True:
        pages = await pages_in_challenge(context)
        if pages:
            break
        if time.monotonic() >= deadline:
            return True
        await asyncio.sleep(0.25)
    for _ in range(attempts):
        removed = await clear_cookies(context)
        if log:
            log('cloudflare challenge: cleared %d cookies' % len(removed))
        for page in await pages_in_challenge(context):
            try:
                await page.reload(wait_until='commit', timeout=30000)
            except Exception:
                pass
        deadline = time.monotonic() + wait
        while True:
            pages = await pages_in_challenge(context)
            if not pages:
                return True
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)
    return False
