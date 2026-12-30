"""One public HTTPS GET. No proxy, cookies, ambient credentials or redirects."""

import http.client
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urlsplit


class VisionError(ValueError):
    """Only constant, user-safe messages may cross the provider boundary."""


_TIMEOUT = 12
_V6_UNICAST = ipaddress.ip_network('2000::/3')
_SPECIAL = tuple(map(ipaddress.ip_network, (
    '192.0.0.0/24', '192.88.99.0/24', '2001::/23', '2002::/16', '3fff::/20',
)))


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise VisionError('image download timeout')
    return seconds


def _public(ip):
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or
            (ip.version == 6 and ip not in _V6_UNICAST) or
            any(ip in block for block in _SPECIAL)):
        raise VisionError('image requires a public HTTPS address')
    return ip


def _address(host):
    try:
        return _public(ipaddress.ip_address(host))
    except VisionError:
        raise
    except ValueError:
        pass
    # Reject legacy numeric spellings (octal, hex, short IPv4) rather than
    # letting the platform resolver interpret them as names or loopback.
    try:
        socket.inet_aton(host)
    except OSError:
        pass
    else:
        raise VisionError('image requires a public HTTPS address')
    labels = host.split('.')
    if (len(host) > 253 or len(labels) < 2 or labels[-1] in
            {'local', 'localhost', 'internal', 'lan', 'home', 'arpa', 'onion'} or
            any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                for label in labels)):
        raise VisionError('image requires a public HTTPS hostname')
    # Absolute DNS name, no search suffix. Validate every answer, then pin one.
    rows = socket.getaddrinfo(host + '.', 443, type=socket.SOCK_STREAM)
    ips = [_public(ipaddress.ip_address(row[4][0])) for row in rows]
    if not ips:
        raise VisionError('image hostname unavailable')
    return ips[0]


def fetch(url, limit):
    try:
        return _fetch(url, limit)
    except VisionError:
        raise
    except (OSError, ValueError, http.client.HTTPException, OverflowError):
        raise VisionError('image HTTPS download failed') from None


def _fetch(url, limit):
    if (not isinstance(url, str) or not 1 <= len(url) <= 8192 or
            not url.isascii() or not url.isprintable() or any(c in url for c in ' #\\')):
        raise VisionError('invalid image URL')
    parts = urlsplit(url)
    host = parts.hostname
    if (parts.scheme != 'https' or not host or parts.port not in (443, None) or
            '@' in parts.netloc or '%' in parts.netloc or parts.netloc.endswith(':')):
        raise VisionError('public HTTPS image URL required')
    authority = f'[{host}]' if ':' in host else host
    if parts.netloc.lower() not in (authority, authority + ':443'):
        raise VisionError('invalid HTTPS authority')
    deadline = time.monotonic() + _TIMEOUT
    ip = _address(host)
    family = socket.AF_INET if ip.version == 4 else socket.AF_INET6
    context = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, port=443, timeout=_remaining(deadline), context=context)
    # Do not let HTTPConnection.connect() perform a second DNS lookup.
    conn.auto_open = False
    try:
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(_remaining(deadline))
            raw.connect((str(ip), 443))
            raw.settimeout(_remaining(deadline))
            tls = conn.sock = context.wrap_socket(raw, server_hostname=host)
            target = parts.path or '/'
            if parts.query:
                target += '?' + parts.query
            tls.settimeout(_remaining(deadline))
            conn.request('GET', target, headers={'Accept': 'image/png,image/jpeg,image/webp',
                                                'Connection': 'close'})
            with conn.getresponse() as response:
                if response.status != 200 or response.getheader('Content-Encoding', 'identity') != 'identity':
                    raise VisionError('image HTTPS response rejected')
                mime = response.headers.get_content_type()
                if mime not in ('image/png', 'image/jpeg', 'image/webp'):
                    raise VisionError('unsupported image content type')
                length = response.getheader('Content-Length')
                if length is not None and (not length.isdecimal() or int(length) > limit or response.chunked):
                    raise VisionError('invalid image size or byte limit exceeded')
                data = bytearray()
                while len(data) <= limit and not response.isclosed():
                    tls.settimeout(_remaining(deadline))
                    chunk = response.read1(min(65536, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) > limit or (length is not None and len(data) != int(length)):
                    raise VisionError('invalid image size or byte limit exceeded')
                return mime, bytes(data)
    finally:
        conn.close()
