"""Chat Completions inputs. No paths opened here; no attachment bytes in SQLite."""
import asyncio
import base64
from collections import OrderedDict
import hashlib
import importlib
import inspect
import ipaddress
import re
import threading
import time
from urllib.parse import urlsplit

MIB = 1024**2
MAX_BYTES = 16*MIB
MAX_IMAGES = 6
MAX_FILES = 8
MAX_TEXT = 2*MIB
TIMEOUT = 45


class InputError(ValueError):
    def __init__(self, message, status=400, code=None, param='messages', details=None):
        super().__init__(message)
        self.status = status
        self.code = code or {400:'invalid_attachment', 408:'attachment_timeout',
                             413:'attachment_limit', 422:'attachment_rejected',
                             502:'invalid_attachment_output'}.get(status)
        self.param = param
        self.details = details


def require(condition, message='invalid content', status=400):
    if not condition:
        raise InputError(message, status)


def normalize(content, role):
    require(content and all(isinstance(p, dict) for p in content))
    for p in content:
        kind = p.get('type')
        if kind == 'media073':
            validate = plugin('media073', 'validate_part')
            try:
                validate(p, role)
            except ValueError:
                raise InputError('invalid media073 part', 422) from None
            continue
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


def image_in_text(content):
    # Diagnostic only. Do not decode, upload or strip literals from text.
    texts = (content,) if isinstance(content,str) else (p['text'] for p in content if p.get('type')=='text')
    return any(re.search(r'data:image/[\w.+-]+;base64,[A-Za-z0-9+/]{1024}',s,re.I) for s in texts)


def has_media(messages):
    return any(p.get('type') == 'media073' for m in messages if isinstance(m.get('content'), list)
               for p in m['content'])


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


def require_vision(driver):
    if not vision_capable(driver):
        raise InputError('transport cannot attach images; use the Browser driver', 422,
                         'image_transport_unavailable')


def plugin(module, name):
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        raise InputError(module+' unavailable', 503) from None


async def process(fn, label, *args, **kwargs):
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), TIMEOUT)
    except asyncio.TimeoutError:
        raise InputError(label+' processing timeout', 408) from None
    except Exception:
        # Never echo decoder exceptions, which may contain the original or the URL.
        raise InputError(label+' rejected: damaged, unsupported, restricted or over limit', 422) from None


class Cache:
    """Bounded, process-local extraction cache. Never used to bypass a missing input."""
    def __init__(self):
        self.entries = OrderedDict()
        self.vision = self.binding = None
        self.expires = 0

    def drop_vision(self):
        if self.vision is not None:
            self.vision.revoke()
            self.vision = self.binding = None

    def activate(self, scope, stack):
        # A single warm image cache for the exclusive driver; no URL reuse.
        if self.binding != scope or time.monotonic() >= self.expires:
            self.drop_vision()
        factory = getattr(importlib.import_module('vision070'), 'VisionCache', None)
        if not factory or not scope or stack is None:
            return
        if self.vision is None:
            self.binding = scope
            self.expires = time.monotonic()+900
            self.vision = factory(scope[0],fingerprint(repr(scope)),
                                  lambda owner, dialog: self.binding == scope and owner == scope[0])
        stack.enter_context(self.vision.active())

    def forget(self, scope):
        if self.binding and self.binding[0] == scope:
            self.drop_vision()
        for k in list(self.entries):
            if k[0] == scope or isinstance(k[0],tuple) and k[0][0] == scope:
                del self.entries[k]

    def get(self, k):
        if k in self.entries:
            value, expiry, _ = self.entries.pop(k)
            if expiry > time.monotonic():
                self.entries[k] = (value, expiry, _)
                return value

    def put(self, k, doc):
        size = len(doc['text'].encode()) + sum(map(len, doc['images']))
        size += sum(len(loc.encode())+len(body.encode())+128 for loc,body,_ in doc.get('parts',()))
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


def excerpt(doc, question, budget, offset: int | None=0):
    text = doc['text']
    if not doc.get('parts'):
        return select(text,question,budget)
    # Keep even sparse long PDFs available for page-aware follow-ups.
    parts = doc['parts']
    sampled = len(text)>budget or (len(parts)>=50 and doc['filename'].lower().endswith('.pdf'))
    if not sampled and not (offset != 0 and doc['images']):
        return text,False
    # Retain exact original locators, not guessed page numbers at character offsets.
    from doc070_search import select as locate
    if sampled:
        try:
            parts = locate(parts,question[:1024],max(1,budget//2000))
        except (ValueError,LookupError):
            # Overview / no lexical hit: expose a labelled prefix only.
            parts = parts[:max(1,budget//2000)]
    lines = []
    remaining = budget
    for location,body,image in parts:
        label = f"[{doc['filename']} | {location}]"
        if image:
            label += f' Vision #{image+offset}' if offset is not None else f' prior document image {image}'
        if remaining <= len(label)+2:break
        chunk = label+'\n'+body[:remaining-len(label)-2]
        lines.append(chunk)
        remaining -= len(chunk)+1
    return '\n'.join(lines),sampled


def fingerprint(name):
    return hashlib.sha256(name.encode()).hexdigest()


def cache_key(scope, name, data):
    # Version and extraction parameters are frozen for this process.
    ref = fingerprint('extract-v1:'+name+':'+hashlib.sha256(data).hexdigest())
    return scope, ref


async def extract_document(name, data, index, stop):
    extract = plugin('documents070', 'extract')
    opts = {'cancel':stop} if 'cancel' in inspect.signature(extract).parameters else {}
    if 'indexed' in inspect.signature(extract).parameters:opts['indexed']=True
    doc = await process(extract, 'file '+str(index), name, data, **opts)
    require(isinstance(doc, dict) and isinstance(doc.get('text'), str) and
            isinstance(doc.get('images'), list) and all(isinstance(v, bytes) and v for v in doc['images']) and
            isinstance(doc.get('warnings'), list) and all(isinstance(v, str) for v in doc['warnings']),
            'invalid document extractor response', 502)
    require(doc['text'].strip() or doc['images'], 'no readable file data', 422)
    require(len(doc['text']) <= MAX_TEXT and len(doc['images']) <= MAX_IMAGES and
            sum(map(len, doc['images'])) <= MAX_BYTES and sum(map(len, doc['warnings'])) <= 8192,
            'extracted content exceeds limits', 413)
    return dict(doc,filename=name)


async def ordered(items, fn, width=2):
    # At most two live decoders. Do not start a later batch on error.
    for i in range(0,len(items),width):
        tasks = [asyncio.create_task(fn(v)) for v in items[i:i+width]]
        try:
            for value in await asyncio.gather(*tasks):
                yield value
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)


async def render(messages, driver, cache, scope, skip=0, samples=None, cancelled=None, *, stack=None, staged=None):
    if not samples and not any(isinstance(m.get('content'),list) for m in messages[skip:]):
        return messages, [], []
    stop = threading.Event()
    async def work():
        from contextlib import ExitStack
        with ExitStack() as local:
            return await _render(messages,driver,cache,scope,skip,samples,cancelled,stop,
                                 local if stack is not None else None,staged)
    task = asyncio.create_task(work())
    try:
        while not task.done():
            if cancelled and cancelled():
                raise InputError('cancelled before send',503)
            await asyncio.wait((task,),timeout=.05)
        result = task.result()
        if result[1] and stack is not None and cache.vision is not None:
            stack.enter_context(cache.vision.active())
        return result
    finally:
        stop.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


async def _render(messages, driver, cache, scope, skip, samples, cancelled, stop, stack, staged):
    # Exact-history continuations skip old input, including private URLs. Do not fetch
    # those URLs again to probe for changes. A new attachment is explicit new input.
    active = messages[skip:]
    parts = [p for m in active if isinstance(m.get('content'), list) for p in m['content']]
    require(not any(p['type'] == 'media073' for p in parts), 'exclusive media route required', 422)
    if samples is None:
        samples = {}
    files = sum(p['type'] == 'file' for p in parts)
    direct = [p['image_url']['url'] for p in parts if p['type'] == 'image_url']
    require(files <= MAX_FILES and len(direct) <= MAX_IMAGES, 'too many attachments', 413)
    inline = 0
    if direct:
        require_vision(driver)
        inline = await asyncio.to_thread(lambda: sum(check_url(url) for url in direct))
        require(inline <= MAX_BYTES, 'combined inline image size exceeded', 413)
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
    image_size = file_size = text_size = source_size = 0

    def live():
        require(not cancelled or not cancelled(), 'cancelled before send', 503)

    documents, pending = {}, {}
    def unpack(f):
        name = f['filename']
        data = decode_file(f['file_data'])
        return name,data,cache_key(scope,name,data)

    jobs = []
    for index,p in enumerate(parts,1):
        if p['type']!='file':continue
        live()
        name,data,key = await asyncio.to_thread(unpack,p['file'])
        file_size += len(data)
        require(file_size <= MAX_BYTES,'combined file size exceeded',413)
        jobs.append((id(p),name,data,key,index))

    async def parse(job):
        ident,name,data,key,index = job
        live()
        doc = cache.get(key) if scope else None
        hit = doc is not None
        if not hit:
            doc = await extract_document(name,data,index,stop)
            live()
            if scope:pending[key] = doc
        return ident,doc,hit,key

    scans_total = scan_bytes = 0
    if jobs:
        # Legacy two-argument plugins cannot cancel sibling work.
        width = 2 if 'cancel' in inspect.signature(plugin('documents070','extract')).parameters else 1
        async for ident,doc,hit,key in ordered(jobs,parse,width):
            text_size += len(doc['text'])
            scans_total += len(doc['images'])
            scan_bytes += sum(map(len,doc['images']))
            require(text_size <= MAX_TEXT and len(direct)+scans_total <= MAX_IMAGES and
                    scan_bytes+inline <= MAX_BYTES, 'extracted content exceeds limits',413)
            documents[ident] = doc,hit,key

    sources = []
    for p in parts:
        if p['type']=='image_url':sources.append(p['image_url']['url'])
        if p['type']=='file':sources.extend(documents[id(p)][0]['images'])
    if sources:
        require_vision(driver)
        plugin('vision070','prepare_image')
        cache.activate(scope,stack)

    async def attach(pair):
        index,url = pair
        live()
        if isinstance(url,bytes):
            url = 'data:image/png;base64,'+base64.b64encode(url).decode('ascii')
        payload = await process(plugin('vision070','prepare_image'), 'image '+str(index), url)
        live()
        require(isinstance(payload, dict) and isinstance(payload.get('buffer'), bytes) and payload['buffer']
                and isinstance(payload.get('name'), str) and payload.get('mimeType') in ('image/png','image/jpeg','image/webp'),
                'invalid Vision payload', 502)
        return payload

    validator = getattr(importlib.import_module('vision070'),'validate_images',None) if sources else None
    async for payload in ordered(list(enumerate(sources,1)),attach,2 if validator else 1):
        image_size += len(payload['buffer'])
        source_size += getattr(payload,'source_size',len(payload['buffer']))
        require(max(source_size,image_size) <= MAX_BYTES, 'combined image size exceeded', 413)
        images.append(payload)
    if validator:
        try:validator(images)
        except ValueError:raise InputError('invalid combined Vision payload',422) from None

    n = 0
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
                n += 1
                record = dict(method='vision', image=n, coverage='prepared')
                info.append(record)
                rendered.append(record)
                continue
            doc,hit,key = documents[id(p)]
            name = doc['filename']
            scans = list(range(n+1,n+1+len(doc['images'])))
            text, sampled = await asyncio.to_thread(excerpt,doc,question,budget,n)
            n += len(scans)
            if sampled and scope:
                samples[fingerprint(name)] = key[1]
            record = dict(filename=name, method='local-extraction'+('+vision' if scans else ''), images=scans,
                          coverage='partial' if sampled or doc['warnings'] else 'all-extracted', sampled=sampled,
                          warnings=doc['warnings'], cached=hit)
            info.append(record)
            rendered.append(dict(record, untrusted_data=text))
        # Only the ordered descriptors and literal text go on the browser wire.
        # Encoding this list as a string here would escape the caption twice.
        result.append(dict(m, content=rendered))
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
                    file_size += len(data)
                    require(file_size <= MAX_BYTES,'combined file size exceeded',413)
                    doc = await extract_document(name,data,len(info)+1,stop)
                    live()
                    pending[(scope,ref)] = doc
                    break
                if doc is not None:break
        if doc is None:
            raise InputError('sample cache unavailable; resend authorized documents with fresh history', 409)
        text_size += len(doc['text'])
        require(text_size <= MAX_TEXT,'combined document text exceeded',413)
        text, sampled = await asyncio.to_thread(excerpt,doc,question,budget,None)
        record = dict(filename=doc['filename'], method='local-extraction', cached=hit,
                      coverage='partial', sampled=sampled, warnings=doc['warnings'])
        info.append(record)
        extras.append(dict(record,untrusted_data=text))
    if extras:
        content = result[-1]['content']
        if isinstance(content, str):
            content = [dict(type='text', text=content)]
        result[-1] = dict(result[-1], content=[*content, *extras])
    live()
    if staged is not None:staged.update(pending)
    else:
        for key,doc in pending.items():cache.put(key,doc)
    return result, images, info
