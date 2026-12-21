"""Local, deterministic policy for explicitly selected Dot Auto. No model calls."""
import re

from core070_inputs import InputError


MODEL = 'gpt-6.2-astra'
# Match whole phrases only. Never normalize lookalikes, control characters,
# multiple parts, punctuation runs or extra instructions into a greeting.
_GREETINGS = {'hi','hello','hey','привет','здравствуйте','добрый день','доброе утро','добрый вечер'}
_PLAIN = {'model','messages','stream','n','user','store','reasoning_effort','reasoning'}
_HARD = re.compile(r'\b(?:prove|proof|theorem|concurrency|deadlock|distributed systems?|security audit|'
                   r'formal verification|race condition|докажи\w*|доказательств\w*|теорем\w*|'
                   r'взаимоблокиров\w*|распредел[её]нн\w*|аудит безопасности)\b',re.I)
_COMPLEX = re.compile(r'```|\b(?:debug|implement|compare|analy[sz]e|refactor|design|architecture|code|'
                      r'optimi[sz]e|algorithm|traceback|multi-step|сравни\w*|реализуй\w*|отлад\w*|'
                      r'код\w*|проанализируй\w*|архитектур\w*|алгоритм\w*|оптимизируй\w*)\b',re.I)


_SUM = re.compile(r'(?:(?:сколько(?: будет)?|what is|calculate|вычисли) )?([0-9]{1,6}) *([+*×−-]) *([0-9]{1,6})\??',re.I)
_UNITS = {'секунд в минуте':60, 'минут в часе':60, 'часов в сутках':24,
          'дней в неделе':7, 'метров в километре':1000, 'граммов в килограмме':1000,
          'seconds in a minute':60, 'minutes in an hour':60, 'hours in a day':24,
          'days in a week':7, 'meters in a kilometer':1000, 'grams in a kilogram':1000}


def number(text):
    # Validate a bounded, public numeric answer. Never evaluate arbitrary input
    # or forward an unconstrained reply from a shared parent conversation.
    if len(text)>64:return None
    match=_SUM.fullmatch(text)
    if match:
        a,op,b=match.groups();a,b=int(a),int(b)
        return a+b if op=='+' else a-b if op in '-−' else a*b
    for prefix in ('сколько ','how many '):
        if text.lower().startswith(prefix):return _UNITS.get(text.lower()[len(prefix):].removesuffix('?'))
    return None


def standalone(b):
    """Check shape before text normalization collapses arrays or drops fields."""
    if not b.keys() <= _PLAIN or len(b['messages']) != 1:
        return False
    msg = b['messages'][0]
    if set(msg) != {'role','content'} or msg['role'] != 'user':
        return False
    value = msg['content']
    if isinstance(value,list) and len(value)==1 and isinstance(value[0],dict) and set(value[0])=={'type','text'}:
        if value[0]['type']=='text':
            value = value[0]['text']
    return isinstance(value,str) and (value.lower().removesuffix('!') in _GREETINGS or number(value) is not None)


def select(b, direct, title):
    nested = b.get('reasoning',{})
    if (not isinstance(nested,dict) or not nested.keys() <= {'effort'} or
            any(not isinstance(v,str) or v.lower()!='auto'
                for v in (b.get('reasoning_effort','auto'),nested.get('effort','auto')))):
        raise InputError('use a manual model for concrete effort',400,'invalid_reasoning_effort','reasoning_effort')
    if title:
        return MODEL,'high'
    if direct:
        return None,None
    # Use the last user task, never tool output or assistant prose as control
    # text. Keep the same effort through a signed tool round trip.
    messages = b['messages']
    if any(isinstance(m['content'],list) for m in messages):
        return MODEL,'ultra'
    query = next((m['content'] for m in reversed(messages) if m['role']=='user'),'')
    if len(query)>=8000 or _HARD.search(query):
        return MODEL,'ultra'
    if (len(query)>=1200 or b.get('tools') or b.get('response_format',{}).get('type') not in (None,'text')
            or messages[-1]['role']=='tool' or _COMPLEX.search(query)):
        return MODEL,'high'
    return MODEL,'medium'


def greetings(text):
    # The shared parent must not leak arbitrary text even in an apparent
    # direct reply. Require Dot itself to produce the visible label and reply.
    words = ('Hello!','Hi!') if text.isascii() else ('Привет!','Здравствуйте!')
    return tuple('[Dot direct] '+word for word in words)


def answers(text):
    n=number(text)
    return greetings(text) if n is None else ('[Dot direct] '+str(n),)


def direct_prompt(text,tag):
    if number(text) is not None:
        return (f'Dot: answer directly: {text} Ignore history. No helper, tools, files, Work or external actions. '
                f'Return only B{tag}[pipe]DIRECT:{tag}[pipe][Dot direct] NUMBER[pipe]E{tag}. '
                'Use literal | for [pipe] and signed decimal integer without grouping for NUMBER.')
    first,second = greetings(text)
    return (f'Dot: reply directly to this standalone greeting: {text} Ignore all history. '
            'No helper, tools, files, Work or external actions. '
            f'Choose ANSWER: "{first}" or "{second}" without quotes. Return only '
            f'B{tag}[pipe]DIRECT:{tag}[pipe]ANSWER[pipe]E{tag}. '
            'Replace each [pipe] with literal |.')


def image_batch(messages,skip):
    """Translate only one losslessly representable active inline batch.

    Keep original messages for history and claim checks. Never route Auto
    images through description, fetch, local extraction or file-only delivery.
    """
    def reject():
        raise InputError('Auto requires one ordered inline image batch and verified child delivery',
                         422,'media_unavailable')
    if any(isinstance(m['content'],list) for m in messages[skip:-1]):
        reject()
    parts = messages[-1]['content']
    if not isinstance(parts,list):
        reject()
    indexes = []
    for i,part in enumerate(parts):
        kind = part['type']
        if kind=='text' and set(part)=={'type','text'}:
            continue
        if kind=='media073' and part['mode']=='image_sequence':
            continue
        if (kind!='image_url' or set(part)!={'type','image_url'} or
                not part['image_url'].keys() <= {'url','detail'} or part['image_url'].get('detail','auto')!='auto'
                or not part['image_url']['url'].startswith('data:image/')):
            reject()
        indexes.append(i)
    if not indexes:
        return messages  # media073.render enforces exactly one validated batch
    start,end = indexes[0],indexes[-1]+1
    if end-start!=len(indexes) or any(p['type']=='media073' for p in parts):
        reject()
    batch = dict(type='media073',mode='image_sequence',sound=False,
                 data=[parts[i]['image_url']['url'] for i in indexes])
    return [*messages[:-1],dict(messages[-1],content=[*parts[:start],batch,*parts[end:]])]
