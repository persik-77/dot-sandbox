"""Conservative profile adapters. No file I/O or agent execution."""
import json
from copy import deepcopy
from typing import Any

if __package__:
    from .provider_api import AUTO_MODEL, AUTO_LABEL, HERMES_EFFORTS, caps
else:
    from provider_api import AUTO_MODEL, AUTO_LABEL, HERMES_EFFORTS, caps


NAMES = ('hermes', 'opencode', 'openclaw', 'cline', 'continue')
PROVIDER = 'dot-local'
MODEL = caps.DEFAULT
ENV = 'DOT_LOCAL_API_KEY'


def require(ok):
    if not ok:
        raise ValueError('unsupported, ambiguous or changed profile')


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs) and all(type(k) is str for k in result))
    return result


def parse(raw):
    doc = json.loads(raw.decode('utf8'), object_pairs_hook=unique)
    require(type(doc) is dict)
    json.dumps(doc, ensure_ascii=False, allow_nan=False).encode()
    return doc


def encode(doc):
    data = (json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2) + '\n').encode()
    require(parse(data) == doc)
    return data


def yaml_map(raw):
    # Optional; never install a parser, expand anchors or guess at invalid JSON.
    import yaml

    class Strict(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            return unique(self.construct_pairs(node, deep=True))

    text = raw.decode('utf8')
    require(not any(isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken,
                                    yaml.tokens.TagToken, yaml.tokens.DirectiveToken))
                    for t in yaml.scan(text, Loader=Strict)))
    doc = yaml.load(text, Loader=Strict)
    require(type(doc) is dict)
    return doc


def entries(name, client, port, models, legacy=False, *, include_auto=False, old=False, preset=MODEL) -> Any:
    url = f'http://127.0.0.1:{port}/v1'
    headers = {'X-Dot-Client': client, 'X-Dot-Binding': 'dot-auto'}
    catalog = {m: {'name': 'Dot ' + m} for m in models}
    require(type(include_auto) is bool)
    if include_auto:
        catalog[AUTO_MODEL] = {'name': 'Dot Auto (direct greetings / Astra helper)' if old else AUTO_LABEL}
    if name == 'hermes':
        return {'name':'Dot', 'base_url':url, 'key_env':ENV, 'extra_headers':headers,
                'transport':'chat_completions', 'default_model':caps.select_preset(catalog,preset),
                'models':{m:dict(v, supports_tools=True) for m,v in catalog.items()}}
    if name == 'opencode':
        return {'npm':'@ai-sdk/openai-compatible', 'name':'Dot', 'models':catalog,
                'options':{'baseURL':url, 'apiKey':'{env:'+ENV+'}', 'headers':headers}}
    if name == 'openclaw':
        return {'baseUrl':url, 'api':'openai-completions', 'apiKey':'${'+ENV+'}',
                'headers':headers, 'models':[dict(v, id=m, reasoning=True) for m,v in catalog.items()]}
    require(name == 'continue')
    return [{('title' if legacy else 'name'):v['name'], 'provider':'openai', 'model':m,
             'apiBase':url, 'apiKey':('${'+ENV+'}' if legacy else '${{ secrets.'+ENV+' }}'),
             'requestOptions':{'headers':headers}} for m,v in catalog.items()]


def thinking(port, headers, *, old=False, pairs=None, preset=MODEL):
    efforts = dict(HERMES_EFFORTS) if pairs is None else caps.thinking(pairs)
    efforts = {m:levels for m,levels in efforts.items() if any(v not in ('ultra','persistent') for v in levels)}
    require(bool(efforts))
    if old: efforts['gpt-6.2-sol'] = ('high','max','ultra')
    selected = caps.presets(caps.POLICY)[preset][0]
    # Stock custom OpenAI profiles normalize Ultra to Max. Offer Ultra only
    # by explicit preset in dot-local; never reinterpret an incoming Max.
    return {'name':'Dot Thinking', 'base_url':f'http://127.0.0.1:{port}/hermes/v1',
            'key_env':ENV, 'extra_headers':headers, 'transport':'chat_completions',
            'default_model':selected if selected in efforts else next(iter(efforts)),
            'models':{m:dict(name='Dot '+m, supports_tools=True,
                             reasoning_efforts=[v for v in levels if v not in ('ultra','persistent')])
                      for m,levels in efforts.items()}}


def yaml_edit(raw, field, entry, remove, created, record, empty):
    # Touch only our JSON flow-style line(s), not YAML comments, scalars or layout.
    lines = raw.decode().splitlines(keepends=True)
    seq = isinstance(entry, list)
    if not remove and not raw.endswith(b'\n'):
        record['added_newline'] = True
        lines[-1] += '\n'
    if not remove and empty and not seq:
        index, = [i for i,line in enumerate(lines) if line == field + ': {}\n']
        lines[index] = field + ':\n'
    if created and not remove:
        lines.append(field + ':\n')
    index, = [i for i,line in enumerate(lines) if line.rstrip() == field + ':']
    start = index + 1
    stop = next((i for i in range(start,len(lines)) if lines[i].strip() and not lines[i].startswith((' ', '#'))), len(lines))
    indent = next((len(s)-len(s.lstrip()) for s in lines[start:stop] if s.strip() and not s.lstrip().startswith('#')), 2)
    require(indent > 0)
    items = (('- ',v) for v in entry) if seq else ((k+': ',v) for k,v in entry.items())
    block = [' '*indent + label + json.dumps(item) + '\n' for label,item in items]
    if remove:
        position, = [i for i in range(start,stop) if lines[i:i+len(block)] == block]
        del lines[position:position+len(block)]
        if created:
            del lines[index]
        elif empty and not seq:
            lines[index] = field + ': {}\n'
        if record.get('added_newline') and stop == len(raw.decode().splitlines()) and lines:
            lines[-1] = lines[-1].removesuffix('\n')
    else:
        lines[stop:stop] = block
    return ''.join(lines).encode()


def edit(raw, path, record, models, remove=False):
    """Record only Dot's additions, never a copy of the user's other fields."""
    name = record['client'].split('-')[0]
    yaml = path.suffix == '.yaml' and not raw.lstrip().startswith((b'{', b'['))
    doc = yaml_map(raw) if yaml else parse(raw)
    previous = deepcopy(doc)
    legacy = name == 'continue' and path.suffix == '.json'
    require(not any(k in doc for k in ('schemaVersion','configVersion','schema_version')))
    if name != 'continue' or legacy:
        require('version' not in doc and 'schema' not in doc)
    old = remove and 'catalog073' not in record and 'sol-6.2-high' in raw.decode()
    # Rollback always uses the exact catalog installed, never today's discovery.
    pairs = None
    if 'pairs100' in record:
        pairs = caps.sanitized(record['pairs100'])
        models = caps.presets(pairs)
    preset = caps.select_preset(models,record.get('model',MODEL))
    if old: models = [*models, 'sol-6.2-ultra','sol-6.2-max','sol-6.2-high']
    entry = entries(name, record['client'], record['port'], models, legacy,
                    include_auto=record.get('include_auto',False), old=old, preset=preset)
    if not remove:
        record['created'] = []
        record['enabled'] = False
    created = record['created']
    if name == 'continue':
        require(legacy or doc.get('schema') == 'v1')
        values: list[dict] = doc['models']
        require(type(values) is list and values and all(isinstance(v,dict) for v in values))
        field = 'title' if legacy else 'name'
        labels = {item[field] for item in entry}
        existing = [v for v in values if v.get(field) in labels]
        if remove:
            require(len(existing) == len(entry) and all(v in existing for v in entry))
            doc['models'] = [v for v in values if v not in existing]
        else:
            require(not existing)
            values.extend(entry)
        field = 'models'
    else:
        if name == 'hermes':
            require('custom_providers' not in doc)
        if name == 'opencode':
            require(doc.get('$schema','https://opencode.ai/config.json') == 'https://opencode.ai/config.json')
            disabled = doc.get('disabled_providers', [])
            require(type(disabled) is list and all(type(v) is str for v in disabled) and PROVIDER not in disabled)
            if 'enabled_providers' in doc:
                enabled = doc['enabled_providers']
                require(type(enabled) is list and all(type(v) is str for v in enabled))
                if remove and record['enabled']:
                    require(enabled.count(PROVIDER) == 1)
                    enabled.remove(PROVIDER)
                elif not remove and PROVIDER not in enabled:
                    enabled.append(PROVIDER)
                    record['enabled'] = True
            elif remove:
                require(not record['enabled'])
        if name == 'openclaw':
            require('$include' not in doc)
        field = 'provider' if name == 'opencode' else 'providers'
        current = doc
        parents = []
        for part in (['models',field] if name == 'openclaw' else [field]):
            if part not in current:
                require(not remove)
                created.append(part)
                current[part] = {}
            parents.append((current,part))
            current = current[part]
            require(type(current) is dict and '$include' not in current)
        entry = {PROVIDER:entry}
        if name == 'hermes':
            # A pre-0.7.2 record owns only dot-local. Never adopt another entry.
            if not remove:
                record['thinking'] = pairs is None or any(v in ('high','xhigh','max') for levels in pairs.values() for v in levels)
            if record.get('thinking') is True:
                entry['dot-thinking'] = thinking(record['port'],entry[PROVIDER]['extra_headers'],old=old,pairs=pairs,preset=preset)
        if remove:
            for label,value in entry.items():
                require(current.pop(label,None) == value)
            for parent,part in reversed(parents):
                if part in created and not parent[part]:
                    del parent[part]
        else:
            require(not current.keys() & entry.keys())
            current.update(entry)
    require(doc != previous)
    if not yaml:
        return encode(doc)
    empty = (doc if remove else previous).get(field) == {}
    data = yaml_edit(raw, field, entry, remove, field in created and (not remove or field not in doc), record, empty)
    require(yaml_map(data) == doc)
    return data
