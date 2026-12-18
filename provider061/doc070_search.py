"""Purely local lexical retrieval. Keep locators, source order and table headers."""
import heapq
import re


def _terms(text):
    return set(re.findall(r'\w+', text.casefold()))


def _windows(body):
    start = 0
    while True:
        yield start, body[start:start + 1800]
        if start + 1800 >= len(body):
            break
        start += 1640


def _references(phrase):
    refs = set()
    for label, unit in (('page', r'page|стр\.?|страниц[аеуы]?'),
                        ('slide', r'slide|слайд[аеу]?')):
        for number in re.findall(rf'\b(?:{unit})\s*[#№:]?\s*(\d+)\b', phrase):
            refs.add(f'{label} {number}')
    return refs


def select(parts, query, limit):
    phrase = query.strip().casefold()
    terms = _terms(phrase)
    refs = _references(phrase)
    if not terms:
        raise ValueError('empty document search terms')
    headers = {}
    candidates = []
    heading = None
    for index, (loc, body, image) in enumerate(parts):
        if re.match(r'paragraph \d+ (heading|title|заголовок)', loc, re.I):
            heading = index
        header = heading
        if loc.startswith(('row ', 'sheet ')):
            group = loc.rsplit('row ', 1)[0]
            header = headers.setdefault(group, index)
        location = _terms(loc)
        addressed = loc.split(' table ', 1)[0] in refs
        if refs and loc.startswith(('page ', 'slide ')) and not addressed:
            continue
        for start, window in _windows(body):
            words = _terms(window)
            overlap = len(terms & (words | location))
            if not overlap and not addressed:
                continue
            exact = phrase in window.casefold() or phrase == loc.casefold()
            score = (addressed, exact, overlap, len(terms & words), -index, -start)
            candidates.append((score, index, start, header))
    if not candidates:
        raise LookupError('no matching document fragments')
    chosen = set()
    for _, index, start, header in heapq.nlargest(limit, candidates):
        chosen.add((index, start))
        if header is not None and header != index:
            chosen.add((header, 0))
    selected = []
    for index, start in sorted(chosen):
        loc, body, image = parts[index]
        if len(body) > 1800:
            loc += f' chars {start + 1}-{min(start + 1800, len(body))}'
        selected.append((loc, body[start:start + 1800], image))
    return selected
