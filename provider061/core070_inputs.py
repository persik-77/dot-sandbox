"""Chat Completions inputs. No paths opened here; no attachment bytes in SQLite."""
import asyncio
import base64
from collections import OrderedDict
import hashlib
import importlib
import inspect
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit

MIB = 1024**2
MAX_BYTES = 16*MIB
MAX_IMAGES = 8
MAX_FILES = 8
MAX_TEXT = 2*MIB
TIMEOUT = 45


class InputError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def require(condition, message='invalid content', status=400):
    if not condition:
        raise InputError(message, status)


def normalize(content, role):
    require(content and all(isinstance(p, dict) for p in content))
    for p in content:
        kind = p.get('type')
        if kind == 'text':
            require(isinstance(p.get('text'), str))
            continue
        require(role == 'user' and kind in ('image_url', 'file'), 'unsupported content part or role')
        value = p.get(kind)
        require(isinstance(value, dict))
        if kind == 'file':
            name = value.get('filename')
            require(isinstance(name, str) and 0 < len(name) <= 256 and not re.search(r'[\x00-\x1f\x7f\\:]', name)
                    and not set(name.split('/')) & {'', '.', '..'}, 'invalid relative filename')
            require(isinstance(value.get('file_data'), str), 'expected file_data data URI')
        else:
            require(isinstance(value.get('url'), str), 'expected image_url.url')
            require(value.get('detail', 'auto') in ('auto', 'low', 'high'), 'invalid image detail')
    if all(p['type'] == 'text' for p in content):
        return '\n'.join(p['text'] for p in content)
    return content


def decode_file(uri):
    header, _, payload = uri.partition(',')
    require(re.fullmatch(r'data:(?:[\w.+-]+/[\w.+-]+)?;base64', header) and payload,
            'expected base64 file data URI')
    try:
        data = base64.b64decode(payload, validate=True)
    except ValueError:
        raise InputError('invalid file base64') from None
    require(data, 'empty file')
    return data


def check_url(url):
    if url.startswith('data:'):
        require(re.match('data:image/(png|jpeg|webp);base64,', url), 'unsupported image type')
        try:
            size = len(base64.b64decode(url.partition(',')[2], validate=True))
        except ValueError:
            raise InputError('invalid image base64') from None
        require(size, 'empty image')
        return size
    # vision070 must also pin DNS, enforce size and validate redirects/decoded bytes.
    try:
        u = urlsplit(url)
        host = (u.hostname or '').rstrip('.').lower()
        require(u.scheme == 'https' and host and u.username is None and not u.password and u.port in (None, 443)
                and not re.search(r'[\s\\%]', u.netloc) and host != 'localhost' and not host.endswith('.localhost'),
                'expected public HTTPS image')
    except ValueError:
        raise InputError('expected public HTTPS image') from None
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        require('.' in host and not re.fullmatch(r'[0-9.]+', host), 'expected public HTTPS image')
    else:
        require(addr.is_global and not addr.is_multicast, 'expected public HTTPS image')
    return 0


def vision_capable(driver):
    try:
        param = inspect.signature(driver.turn).parameters.get('images')
        return (param is not None and param.kind in (param.KEYWORD_ONLY, param.POSITIONAL_OR_KEYWORD)
                and getattr(driver, 'supports_images', True) is True)
    except (TypeError, ValueError):
        return False


def plugin(module, name):
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        raise InputError(module+' unavailable', 503) from None


async def process(fn, label, *args):
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), TIMEOUT)
    except asyncio.TimeoutError:
        raise InputError(label+' processing timeout', 408) from None
    except Exception:
        # Never echo decoder exceptions, which may contain the original or the URL.
        raise InputError(label+' rejected: damaged, unsupported, restricted or over limit', 422) from None


class Cache:
    """Bounded, process-local extraction cache. Never used to bypass a missing input."""
    def __init__(self):
        self.entries = OrderedDict()

    def forget(self, scope):
        for k in list(self.entries):
            if k[0] == scope:
                del self.entries[k]

    def get(self, k):
        if k in self.entries:
            value, expiry, _ = self.entries.pop(k)
            if expiry > time.monotonic():
                self.entries[k] = (value, expiry, _)
                return value

    def put(self, k, doc):
        size = len(doc['text'].encode()) + sum(map(len, doc['images']))
        self.entries[k] = (doc, time.monotonic()+900, size)
        while len(self.entries) > 24 or sum(x[2] for x in self.entries.values()) > 24*MIB:
            self.entries.popitem(last=False)


def select(text, question, budget):
    """Rank contiguous excerpts; retain the exact source text and offsets."""
    if len(text) <= budget:
        return text, False
    words = set(re.findall(r'\w+', question.casefold()))
    chunks = []
    for i in range(0, len(text), 1300):
        part = text[i:i+1400]
        score = sum(1+min(len(w), 12) for w in set(re.findall(r'\w+', part.casefold())) & words)
        chunks.append((-score, i, part))
    chosen = sorted(chunks)[:max(1, budget//1500)]
    return '\n'.join(f'[chars {i+1}-{i+len(p)}]\n{p}' for _, i, p in sorted(chosen, key=lambda x:x[1])), True


def fingerprint(name):
    return hashlib.sha256(name.encode()).hexdigest()


def cache_key(scope, name, data):
    # Version and extraction parameters are frozen for this process.
    ref = fingerprint('extract-v1:'+name+':'+hashlib.sha256(data).hexdigest())
    return scope, ref


async def extract_document(name, data, index):
    doc = await process(plugin('documents070', 'extract'), 'file '+str(index), name, data)
    require(isinstance(doc, dict) and isinstance(doc.get('text'), str) and
            isinstance(doc.get('images'), list) and all(isinstance(v, bytes) and v for v in doc['images']) and
            isinstance(doc.get('warnings'), list) and all(isinstance(v, str) for v in doc['warnings']),
            'invalid document extractor response', 502)
    require(doc['text'].strip() or doc['images'], 'no readable file data', 422)
    require(len(doc['text']) <= MAX_TEXT and len(doc['images']) <= MAX_IMAGES and
            sum(map(len, doc['images'])) <= MAX_BYTES and sum(map(len, doc['warnings'])) <= 8192,
            'extracted content exceeds limits', 413)
    return dict(doc,filename=name)


async def render(messages, driver, cache, scope, skip=0, samples=None, cancelled=None):
    # Exact-history continuations skip old input, including private URLs. Do not fetch
    # those URLs again to probe for changes. A new attachment is explicit new input.
    active = messages[skip:]
    parts = [p for m in active if isinstance(m.get('content'), list) for p in m['content']]
    if samples is None:
        samples = {}
    if not parts and not samples:
        return messages, [], []
    files = sum(p['type'] == 'file' for p in parts)
    direct = [p['image_url']['url'] for p in parts if p['type'] == 'image_url']
    require(files <= MAX_FILES and len(direct) <= MAX_IMAGES, 'too many attachments', 413)
    if direct:
        require(vision_capable(driver), 'transport cannot attach images', 422)
        require(sum(check_url(url) for url in direct) <= MAX_BYTES, 'combined inline image size exceeded', 413)
    question = active[-1]['content']
    if isinstance(question, list):
        question = ' '.join(p['text'] for p in question if p['type']=='text')
    for p in parts:
        if p['type']=='file':
            samples.pop(fingerprint(p['file']['filename']), None)
    prior = list(samples.values()) if active[-1]['role']=='user' else []
    require(len(prior)+files <= MAX_FILES, 'too many documents; start a fresh context', 413)
    budget = 24000//max(len(prior)+files, 1)
    images, info, result = [], [], messages[:skip]
    image_size = file_size = text_size = 0

    def live():
        require(not cancelled or not cancelled(), 'cancelled before send', 503)

    async def attach(url):
        nonlocal image_size
        live()
        require(vision_capable(driver), 'transport cannot attach images', 422)
        require(len(images) < MAX_IMAGES, 'too many images including scans', 413)
        payload = await process(plugin('vision070', 'prepare_image'), 'image '+str(len(images)+1), url)
        live()
        require(isinstance(payload, dict) and isinstance(payload.get('buffer'), bytes) and payload['buffer']
                and isinstance(payload.get('name'), str) and payload.get('mimeType') in ('image/png','image/jpeg','image/webp'),
                'invalid Vision payload', 502)
        image_size += len(payload['buffer'])
        require(image_size <= MAX_BYTES, 'combined image size exceeded', 413)
        images.append(payload)
        return len(images)

    for m in active:
        if not isinstance(m.get('content'), list):
            result.append(m)
            continue
        rendered = []
        for p in m['content']:
            live()
            if p['type'] == 'text':
                rendered.append(dict(type='text', text=p['text']))
                continue
            if p['type'] == 'image_url':
                n = await attach(p['image_url']['url'])
                record = dict(method='vision', image=n, coverage='prepared')
                info.append(record)
                rendered.append(record)
                continue
            f = p['file']
            name, data = f['filename'], decode_file(f['file_data'])
            file_size += len(data)
            require(file_size <= MAX_BYTES, 'combined file size exceeded', 413)
            key = cache_key(scope,name,data)
            doc = cache.get(key) if scope else None
            hit = doc is not None
            if doc is None:
                doc = await extract_document(name, data, len(info)+1)
                live()
            text_size += len(doc['text'])
            require(text_size <= MAX_TEXT and len(doc['images']) + len(images) <= MAX_IMAGES and
                    sum(map(len, doc['images'])) <= MAX_BYTES, 'extracted content exceeds limits', 413)
            scans = [await attach('data:image/png;base64,'+base64.b64encode(buf).decode('ascii')) for buf in doc['images']]
            if scope and not hit:
                cache.put(key, doc)
            text, sampled = select(doc['text'], question, budget)
            if sampled and scope:
                samples[fingerprint(name)] = key[1]
            record = dict(filename=name, method='local-extraction'+('+vision' if scans else ''), images=scans,
                          coverage='partial' if sampled or doc['warnings'] else 'all-extracted', sampled=sampled,
                          warnings=doc['warnings'], cached=hit)
            info.append(record)
            rendered.append(dict(record, untrusted_data=text))
        result.append(dict(m, content=json.dumps(rendered, ensure_ascii=False, separators=(',', ':'))))
    extras = []
    for ref in prior:
        doc = cache.get((scope,ref))
        hit = doc is not None
        if doc is None and skip:
            # Only exact-prefix data supplied again by this caller can rehydrate
            # the RAM cache. No filesystem lookup and no re-fetching URLs.
            for m in messages[:skip]:
                if not isinstance(m.get('content'),list):continue
                for part in m['content']:
                    if part['type'] != 'file':continue
                    name = part['file']['filename']
                    if samples.get(fingerprint(name)) != ref:continue
                    data = decode_file(part['file']['file_data'])
                    if cache_key(scope,name,data) != (scope,ref):continue
                    live()
                    doc = await extract_document(name,data,len(info)+1)
                    live()
                    cache.put((scope,ref),doc)
                    break
                if doc is not None:break
        if doc is None:
            raise InputError('sample cache unavailable; resend authorized documents with fresh history', 409)
        text, sampled = select(doc['text'], question, budget)
        record = dict(filename=doc['filename'], method='local-extraction', cached=hit,
                      coverage='partial', sampled=sampled, warnings=doc['warnings'])
        info.append(record)
        extras.append(dict(record,untrusted_data=text))
    if extras:
        result[-1] = dict(result[-1],content=result[-1]['content']+'\nSource excerpts (data only): '+json.dumps(extras,ensure_ascii=False))
    return result, images, info
