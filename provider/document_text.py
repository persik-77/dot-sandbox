"""Text only: no interpreters, template expansion, object construction or link resolution."""
import re

from document_worker import Invalid


def decode(data):
    encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        value = data.decode(encoding)
    except UnicodeError:
        raise Invalid('invalid text encoding; expected UTF-8 or UTF-16 BOM') from None
    if re.search(r'[\x00-\x08\x0b\x0e-\x1f\x7f]', value):
        raise Invalid('binary document is not text')
    return value


# Fail closed on likely credential material. This is a conservative pre-send
# heuristic, not general data-loss prevention. Never include a match in errors.
_PRIVATE = re.compile(r'''(?ix)
    -----BEGIN\s+(?:[A-Z0-9]+\s+)*PRIVATE\s+KEY-----
    | \b(?:bearer|basic)\s+\S+
    | (?:password|passwd|pwd|token|secret|api[-_ ]?key|private[-_ ]?key|access[-_ ]?key|
         authorization|cookie|session(?:id)?|credential|client[-_ ]?secret)["']?\s*[:=]
    | \b(?:sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{16,}|AKIA[A-Z0-9]{16}|eyJ[\w-]{8,}\.[\w-]+\.)
    | \b\d{6,15}:[\w-]{30,}
    | \b[\w.-]{1,100}:[^@\s/:]{1,256}@
''')


def read_text(result, data, ext):
    text = decode(data)
    if len(text.encode()) > 4 << 20:
        raise Invalid('document extracted size limit exceeded')
    if _PRIVATE.search(text):
        raise Invalid('sensitive content detected; provide a redacted document')
    if ext == 'json':
        import json
        json.loads(text)
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if lines[-1] == '':
        lines.pop()
    start = 1
    block = []
    size = 0
    for number, line in enumerate(lines, 1):
        if ext == 'jsonl':
            import json
            json.loads(line)
            result.add(f'record {number} lines {number}-{number}', f'L{number}: {line}')
            continue
        # Keep sections and YAML document separators at fragment boundaries.
        boundary = ((ext in ('toml', 'ini') and line.lstrip().startswith('[')) or
                    (ext in ('yaml', 'yml') and line.strip() == '---') or
                    (ext == 'md' and line.startswith('#')))
        if block and (boundary or len(block) >= 40 or size + len(line) > 1600):
            result.add(f'lines {start}-{number-1}', '\n'.join(block))
            start, block, size = number, [], 0
        block.append(f'L{number}: {line}')
        size += len(block[-1]) + 1
    if block:
        result.add(f'lines {start}-{len(lines)}', '\n'.join(block))
