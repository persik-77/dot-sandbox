"""Production origin rules. Test loopback injection is isolated and opt-in."""
from __future__ import annotations


PRODUCTION_PREFIX = "https://chatgpt.com/dots/"


def production_ok(url):
    return isinstance(url, str) and url.startswith(PRODUCTION_PREFIX) and "?" not in url and "#" not in url


def allowed_page(url):
    return production_ok(url)


def require_page(url):
    if not allowed_page(url):
        raise ValueError("origin refused")
    return url
