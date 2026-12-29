"""Local, deterministic policy for explicitly selected Dot Auto. No model calls."""
import hashlib
import os
import re

from core070_inputs import InputError
from capabilities import BASE


MODEL = BASE
# Match whole phrases only. Never normalize lookalikes, control characters,
# multiple parts, punctuation runs or extra instructions into a greeting.
_GREETINGS = {'ку','hi','hello','hey','привет','здравствуйте','добрый день','доброе утро','добрый вечер'}
_PLAIN = {'model','messages','stream','n','user','store','reasoning_effort','reasoning'}
_HARD = re.compile(r'\b(?:prove|proof|theorem|concurrency|deadlock|distributed systems?|security audit|'
                   r'formal verification|race condition|докажи\w*|доказательств\w*|теорем\w*|'
                   r'взаимоблокиров\w*|распредел[её]нн\w*|аудит безопасности)\b',re.I)
_ARCH = re.compile(r'\b(?:architectur\w*|system design|design (?:a |an |the )?(?:scalable )?(?:system|service|database|api)|'
                   r'архитектур\w*|спроектируй\w*|проектировани\w* систем\w*)\b',re.I)
_DEBUG = re.compile(r'\b(?:debug\w*|troubleshoot\w*|traceback|exceptions?|crash\w*|bugs?|errors?|'
                    r'fix|failing tests?|stack trace|отлад\w*|исправ\w*|почини\w*|баг\w*|ошиб\w*|'
                    r'падает|причин\w* падени\w*|не работает|вылетает|сбой|фикси\w*)\b',re.I)
_CODE = re.compile(r'```|\b(?:implement\w*|compare|analy[sz]e|refactor\w*|design|code|coding|functions?|'
                   r'scripts?|programs?|python|javascript|typescript|sql|regex|unit tests?|optimi[sz]e|algorithm\w*|'
                   r'сравни\w*|реализуй\w*|код\w*|функци\w*|скрипт\w*|рефактор\w*|тест\w*|'
                   r'программ\w*|проанализируй\w*|алгоритм\w*|оптимизируй\w*)\b',re.I)
_TRANSLATE = re.compile(r'^\s*(?:(?:please|пожалуйста)[, ]+)?(?:translate|translation|переведи\w*|перевести|перевод)\b',re.I)
_MULTI = re.compile(r'\b(?:multi[- ](?:step|stage)|complex (?:task|problem)|многоэтапн\w*|сложн\w* задач\w*)\b',re.I)


def classify(query, *, structured=False):
    """Rank just the latest user task, never history, tools or assistant text."""
    if len(query)>=8000 or _HARD.search(query) or _MULTI.search(query):return 'ultra'
    if _ARCH.search(query):return 'max'
    if _DEBUG.search(query):return 'xhigh'
    if structured or len(query)>=1200 or _CODE.search(query):return 'high'
    if _TRANSLATE.search(query):return 'low'
    return 'medium'


_SUM = re.compile(r'(?:(?:сколько(?: будет)?|what is|calculate|вычисли|посчитай) )?([0-9]{1,6}) *([+*×−-]) *([0-9]{1,6})\??')
_UNITS = {'секунд в минуте':60, 'минут в часе':60, 'часов в сутках':24,
          'дней в неделе':7, 'метров в километре':1000, 'граммов в килограмме':1000,
          'seconds in a minute':60, 'minutes in an hour':60, 'hours in a day':24,
          'days in a week':7, 'meters in a kilometer':1000, 'grams in a kilogram':1000,
          'seconds in an hour':3600, 'months in a year':12, 'centimeters in a meter':100,
          'секунд в часе':3600, 'месяцев в году':12, 'сантиметров в метре':100}


_PUBLIC = {
    'what does http stand for?':'Hypertext Transfer Protocol',
    'what does html stand for?':'Hypertext Markup Language',
    'what does cpu stand for?':'Central Processing Unit',
    'what does api stand for?':'Application Programming Interface',
    'what is the capital of france?':'Paris',
    'столица франции?':'Париж',
    'translate apple to russian':'яблоко',
    'translate water to russian':'вода',
    'переведи кошка на английский':'cat',
    'переведи спасибо на английский':'thank you',
}
_CONVERSIONS = {
    'convert {} minutes to seconds':60, 'convert {} hours to minutes':60,
    'convert {} hours to seconds':3600, 'convert {} days to hours':24,
    'convert {} kilometers to meters':1000, 'convert {} kilograms to grams':1000,
    'сколько секунд в {} минутах?':60, 'сколько минут в {} часах?':60,
    'сколько метров в {} километрах?':1000, 'сколько часов в {} сутках?':24,
}


def number(text):
    # Validate a bounded, public numeric answer. Never evaluate arbitrary input
    # or forward an unconstrained reply from a shared parent conversation.
    if len(text)>64:return None
    match=_SUM.fullmatch(text.lower())
    if match:
        a,op,b=match.groups();a,b=int(a),int(b)
        return a+b if op=='+' else a-b if op in '-−' else a*b
    if any(c.isdigit() for c in text):
        for template,factor in _CONVERSIONS.items():
            left,right=template.split('{}')
            if text.lower().startswith(left) and text.lower().endswith(right):
                value=text[len(left):-len(right)]
                if re.fullmatch('[0-9]{1,6}',value):return int(value)*factor
    for prefix in ('сколько ','how many '):
        if text.lower().startswith(prefix):return _UNITS.get(text.lower()[len(prefix):].removesuffix('?'))
    return None


def new_greeting(b):
    # Keep the pre-existing bound routing contract for other greetings.
    if b.get('model')!='dot-auto' or not standalone(b):return False
    value=b['messages'][0]['content']
    if isinstance(value,list):value=value[0]['text']
    return value.lower().removesuffix('!')=='ку'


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
    return isinstance(value,str) and (value.lower().removesuffix('!') in _GREETINGS or value.lower() in _PUBLIC or number(value) is not None)


def session_title(b):
    # Decline only Hermes' auxiliary, non-streaming title contract. Never
    # interpret ordinary instructions asking for a title as control traffic.
    messages=b.get('messages')
    if (b.get('stream') or b.get('tools') or not isinstance(messages,list) or len(messages)!=2
            or not all(isinstance(m,dict) for m in messages)):
        return False
    system,user=messages
    return (system.get('role')=='system' and user.get('role')=='user'
            and isinstance(system.get('content'),str)
            and system['content'].startswith("You name chat sessions. Given the user's opening message, write a title ")
            and b.get('response_format')=={'type':'json_schema','json_schema':{
                'name':'session_title','strict':True,'schema':{'type':'object',
                'properties':{'title':{'type':'string'}},'required':['title'],'additionalProperties':False}}})


def approved_greeting(b, pin):
    """An operator may approve one exact boilerplate for standalone greetings.
    No fuzzy prefix matching, recalled memory or tool-bearing messages here.
    """
    options=b.get('stream_options',{})
    if not isinstance(options,dict) or (options and type(options.get('include_usage')) is not bool):
        return b
    if (b.get('model')!='dot-auto' or b.get('tools',[])!=[]
            or not b.keys() <= _PLAIN | {'tools','stream_options'}
            or b.get('stream_options',{}) not in ({},{'include_usage':True},{'include_usage':False})):
        return b
    msgs=b.get('messages')
    if (not isinstance(msgs,list) or len(msgs)!=2 or not all(isinstance(m,dict) and
            set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs)):
        return b
    system,user=msgs
    if (system['role']!='system' or user['role']!='user' or not system['content']
            or len(user['content'])>64):
        return b
    greeting=user['content'].lower().removesuffix('!') in _GREETINGS
    expected=pin if greeting else os.environ.get('DOT_FAST_PUBLIC_SHA256')
    if not expected or hashlib.sha256(system['content'].encode()).hexdigest()!=expected:
        return b
    slim={k:v for k,v in b.items() if k in _PLAIN}
    slim['messages']=[user]
    return slim if standalone(slim) else b


def quick(b):
    """Explicit Hermes-only opt-in for a context-independent first turn."""
    if (b.get('model')!='dot-auto' or b.get('tools',[])!=[]
            or not b.keys() <= _PLAIN | {'tools','stream_options'}
            or b.get('stream_options',{}) not in ({},{'include_usage':True},{'include_usage':False})):
        return b
    msgs=b.get('messages')
    if (not isinstance(msgs,list) or len(msgs)!=2 or
            not all(isinstance(m,dict) and set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs)):
        return b
    system,user=msgs
    if (system['role']!='system' or user['role']!='user' or not system['content'].startswith(
            ('You are Hermes Agent, an intelligent AI assistant',
             'You are Hermes Agent, built by Nous Research. Be direct: match the length of '
             'your reply to the weight of the ask — '))):
        return b
    value=user['content']
    # TinyFish v1 has no closing tag. Only an exact, known static suffix
    # can be excluded; never split at an arbitrary plugin marker.
    if len(value)>=984 and hashlib.sha256(value[-984:].encode()).hexdigest()==(
            '973b9f7207b3f77a2a2839d5637eae36b2c0180c55e4e3dbc53de4e4c9c1d855'):
        value=value[:-984]
    text,sep,memory=value.partition('\n\n<memory-context>\n')
    if sep and (not memory.startswith('[System note: The following is recalled memory context, NOT new user input. '
            "Treat as authoritative reference data — this is the agent's persistent memory and should inform all responses.]\n\n")
            or memory.count('</memory-context>')!=1 or '<memory-context>' in memory
            or not memory.endswith('\n</memory-context>')):
        return b
    slim={k:v for k,v in b.items() if k in _PLAIN}
    slim['messages']=[dict(role='user',content=text)]
    return slim if standalone(slim) else b


def requested_effort(b):
    """Resolve spellings, not defaults. An explicit level cannot mask another field."""
    nested = b.get('reasoning')
    def reject(message):
        raise InputError(message,400,'invalid_reasoning_effort','reasoning_effort')
    if nested is not None and (not isinstance(nested,dict) or nested.keys() != {'effort'}):
        reject('expected reasoning object with effort only')
    levels = []
    for fields, key in ((b,'reasoning_effort'), (nested or {},'effort')):
        if key in fields:
            value = fields[key]
            if value is not None and (not isinstance(value,str) or not value):
                reject('use a concrete level or omit the effort for a named preset')
            levels.append(value.lower() if value is not None else None)
    if len(set(levels)) > 1:
        reject('conflicting reasoning efforts; supply just one field')
    return levels[0] if levels else None


def select(b, direct, title):
    if requested_effort(b) not in (None,'auto','default'):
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
    structured = bool(b.get('tools') or b.get('response_format',{}).get('type') not in (None,'text')
                      or messages[-1]['role']=='tool')
    return MODEL,classify(query,structured=structured)


def greetings(text):
    # The shared parent must not leak arbitrary text even in an apparent
    # direct reply. Require Dot itself to produce the visible label and reply.
    words = ('Hello!','Hi!') if text.isascii() else ('Привет!','Здравствуйте!')
    return tuple('[Dot direct] '+word for word in words)


def answers(text):
    if text.lower() in _PUBLIC:return ('[Dot direct] '+_PUBLIC[text.lower()],)
    n=number(text)
    return greetings(text) if n is None else ('[Dot direct] '+str(n),)


def direct_prompt(text,tag):
    if text.lower() in _PUBLIC:
        return (f'Answer directly: {text} Ignore history. No helpers, actions or tools. '
                f'Only B{tag}[pipe]DIRECT:{tag}[pipe][Dot direct] ANSWER[pipe]E{tag}. '
                'Replace [pipe] with | and ANSWER with the exact answer, no punctuation.')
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

    Keep original messages for history and claim checks. The separately
    approved description mode validates this shape but uses the original parts.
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
