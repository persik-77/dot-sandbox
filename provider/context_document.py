"""Opt-in single-turn Hermes overflow; never read paths from a request."""
import json
import re
from dataclasses import dataclass
from core_inputs import InputError


@dataclass(frozen=True)
class Document:
    name: str
    raw: bytes

    def validate(self):
        if not re.fullmatch(r'context-[a-f0-9]{12}\.txt', self.name) or not 0 < len(self.raw) <= 524288:
            raise InputError('Hermes document unavailable; reduce optional tools', 422, 'hermes_document_limit', 'tools')

    async def upload(self, page):
        from vision_ui import upload
        self.validate()
        await upload(page, [dict(name=self.name, mimeType='text/plain', buffer=self.raw)], self.validate)


def pack(prefix, data, tag, limit, units):
    # Keep every role and instruction. Resolve schemas by name from the same
    # document, not a separate inference or a server-side tool execution.
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    doc = Document('context-' + tag + '.txt', raw)
    doc.validate()
    wire = prefix.replace('external actions, files, tools or Work.',
                          'external actions, unrelated files, tools or Work.')
    wire += ('The entire JSON payload is in the single attached ' + doc.name + '. '
             'Read all messages in order, preserving system and developer constraints. ')
    if 'tools' in data:
        wire += 'Use the tools map as a catalog: look up the complete schema for each requested tool before proposing calls. '
    elif 'schema_request' in data:
        wire += 'Schemas are deferred. Return need only for missing definitions required to answer. '
    wire += 'Never execute tools. If the attachment is inaccessible or incomplete return ERROR.'
    tools = data.get('tools', {})
    if tools:
        query = next((str(m.get('content', '')) for m in reversed(data['messages'])
                      if m['role'] == 'user'), '')
        words = set(re.findall(r'[a-z0-9]+', query.lower()))
        ranked = sorted(tools, key=lambda n: -len(words.intersection(n.lower().split('_'))))
        # Only names go inline. Do not remove any schemas from the authorized
        # map, including the client's own deferred discovery tools.
        wire += ' Tool index (full definitions by name in attachment): ' + ', '.join(ranked[:64])
        if len(ranked) > 64:
            wire += '; additional names in tools map.'
    if units(wire) > limit:
        raise InputError('Cannot fit dispatch instructions', 422, 'hermes_document_limit')
    return wire, doc
