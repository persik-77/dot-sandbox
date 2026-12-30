"""Private wave 1: bounded local policy, not model identification."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any
import unittest
from unittest.mock import patch,AsyncMock
import auto_route
import description
import manage
import server
import test_auto_route as auto


CASES = {
    'low': ('Please translate this into French: hello', 'Переведи на английский: привет'),
    'medium': ('How do I make tea?', 'Объясни радугу'),
    'high': ('Write a function', 'Напиши скрипт на Python'),
    'xhigh': ('Debug this function', 'Исправь ошибку в коде'),
    'max': ('Design a system architecture', 'Спроектируй сервис'),
    'ultra': ('Prove this distributed system is safe', 'Докажи корректность алгоритма'),
}


class Policy(unittest.TestCase):
    def test_classifier(self):
        for level,pair in CASES.items():
            for task in pair:
                self.assertEqual(auto_route.classify(task.upper()),level,task)
        self.assertEqual(auto_route.classify('translate: abc',structured=True),'high')
        self.assertEqual(auto_route.classify('x'*1200),'high')
        self.assertEqual(auto_route.classify('x'*8000),'ultra')
        for task,want in [('Write a program that sorts names','high'),('Напиши программу','high'),
                          ('Перевести на русский: hello','low'),('Design a scalable service','max'),
                          ('Найди причину падения приложения','xhigh'),('Analyze a complex multi-stage problem','ultra')]:
            self.assertEqual(auto_route.classify(task),want,task)

    def test_numeric(self):
        for task in ('How many months in a year?', 'Сколько секунд в часе?', 'Посчитай 12+1'):
            self.assertEqual(server.prepare(auto.body(task))[-2:],(None,None))
        for task in ('What ıs 2+2?', '2+2; history', 'Привет!\n', 'How many months in a year??'):
            self.assertIsNotNone(server.prepare(auto.body(task))[-1])


class Routes(unittest.IsolatedAsyncioTestCase):
    turns: list[str]
    api: Any
    route: Any
    root: Path
    d: Any
    asyncSetUp = auto.Routes.asyncSetUp
    open = auto.Routes.open
    source = auto.Routes.source
    send = auto.Routes.send

    async def test_auto_csv_uses_local_text_not_media(self):
        import base64
        raw=base64.b64encode(b'row,code\ndelta,RED421\n').decode()
        part=dict(type='file',file=dict(filename='probe.csv',file_data='data:text/csv;base64,'+raw))
        self.source(['csv074|RED421'])
        body=auto.body([auto.text('Read delta.'),part])
        result=await self.send(body)
        self.assertIn('RED421',self.turns[-1])
        self.assertNotIn(raw,self.turns[-1])
        self.assertTrue(result['dot']['attachments'])
        self.assertTrue(server.requires_media(body['messages'],True))
        await self.send(auto.body([part,auto.photo(24)]),422)
        self.assertEqual(len(self.turns),1)

    async def test_real_wire_and_metadata(self):
        for level,pair in CASES.items():
            for i,task in enumerate(pair):
                self.source([level+str(i)+'|answer'])
                result=await self.send(auto.body(task),path=(auto.CHAT,auto.HERMES)[i])
                self.assertIn(f'model=gpt-6.2-astra reasoning_effort={level}.',self.turns[-1])
                self.assertEqual(result['dot']['requested_effort'],level)
                self.assertIsNone(result['dot']['confirmed_model'])
                self.assertIsNone(result['dot']['confirmed_effort'])

    async def test_placeholder_before_first_write(self):
        self.source(['HELPER_ID|private'])
        with self.assertLogs(level='WARNING'):
            await self.send(auto.body('Translate: Hi',stream=True),409)
        self.assertEqual(len(self.turns),1)

    async def test_neutral_delta_and_reference(self):
        for level,pair in CASES.items():
            b=auto.body(pair[0])
            self.source([level+'|ok'])
            first=await self.send(b)
            b['messages'] += [first['choices'][0]['message'],auto.user('Продолжи')]
            self.source([level+'|more'])
            second=await self.send(b)
            self.assertNotIn(pair[0],self.turns[-1])
            self.source([level+'|last'])
            third=await self.send(auto.body('Continue'),**{'X-Dot-Resume':second['id']})
            for result,wire in zip((second,third),self.turns[-2:]):
                self.assertTrue(result['dot']['resumed'])
                self.assertEqual(result['dot']['requested_effort'],level)
                self.assertIn(f'Continue only helper {level} ',wire)
                self.assertIn(f'reasoning_effort={level}.',wire)

    async def test_signed_continue(self):
        for reference in (False,True):
            helper='refworker' if reference else 'worker'
            h={'X-Dot-Binding':'main'+str(int(reference))}
            b=auto.body('Debug this function',tools=[auto.TOOL])
            self.source([helper+'|{"content":"ok"}'])
            r=await self.send(b,**h)
            b['messages'] += [r['choices'][0]['message'],auto.user('Continue')]
            self.source([helper+'|{"calls":[{"name":"item","arguments":{}}]}'])
            if reference:
                b['messages']=b['messages'][-1:]
                r=await self.send(b,**h,**{'X-Dot-Resume':r['id']})
            else:r=await self.send(b,**h)
            assistant=r['choices'][0]['message']
            b['messages'] += [assistant,dict(role='tool',tool_call_id=assistant['tool_calls'][0]['id'],content='ok')]
            self.source([helper+'|{"content":"done"}'])
            result=await self.send(b,**h)
            self.assertTrue(result['dot']['resumed'])
            self.assertEqual(result['dot']['requested_effort'],'xhigh')

    async def test_no_reassignment(self):
        self.source(['owned|first'])
        first=await self.send(auto.body('Debug it'))
        h={'X-Dot-Resume':first['id']}
        await self.send(auto.body('Continue',tools=[auto.TOOL]),409,**h)
        self.source(['other|private'])
        with self.assertLogs(level='WARNING'):
            await self.send(auto.body('Continue',stream=True),409,**h)
        await self.send(auto.body('Continue'),409,**h)
        self.assertEqual(len(self.turns),2)

    async def test_description_with_approved_bytes(self):
        b=auto.body([auto.text('caption'),auto.photo(12),auto.photo(13)],stream=True)
        headers={'Idempotency-Key':'fixture','X-Dot-Visual-Input':'dot_description'}
        tool=Path(__file__).with_name('description.py')
        grant=subprocess.check_output([sys.executable,'-IB',str(tool),'--binding','main','--request-id','fixture'],
                                      input=json.dumps(b).encode()).decode().strip()
        await self.api.cleanup()
        self.d.start=AsyncMock()
        self.d.close=AsyncMock()
        with patch.dict(os.environ,DOT_AUTO_DESCRIPTION_SHA256=grant),patch.object(manage,'ROOT',self.root), \
                patch.object(manage,'private_key',return_value='a'*48):
            self.api=await manage.start(self.d)
            self.assertNotIn('DOT_AUTO_DESCRIPTION_SHA256',os.environ)
        self.api.freeze()
        self.addAsyncCleanup(self.api.cleanup)
        await self.send(b,400,**headers,**{'Content-Type':'application/json; charset=latin1'})
        await self.send(b,422,**{**headers,'X-Dot-Binding':'wrong'})
        await self.send(b,422,**{**headers,'X-Dot-User':'other'})
        await self.send(b,422,**{**headers,'Idempotency-Key':'wrong'})
        self.assertFalse(self.turns)
        self.source(['worker|A','worker|ABC'])
        result=await self.send(b,**headers)
        dot=result['dot']
        self.assertEqual(dot['visual_input'],'dot_description')
        self.assertIs(dot['child_receipt'],False)
        self.assertIsNone(dot['confirmed_model'])
        self.assertIsNone(dot['confirmed_effort'])
        self.assertEqual(dot['text_deltas'],1)
        self.assertEqual([a['coverage'] for a in dot['attachments']],['prepared','prepared'])
        self.assertIn('description, not by opening files',self.turns[0])
        self.assertNotIn('base64',self.turns[0])
        self.assertEqual(len(self.route.files),2)
        self.assertFalse(self.route.approved)
        self.route.files.clear()
        await self.send(b,409,**headers)
        self.source(['worker|more'])
        more=await self.send(auto.body('more?'),**{'X-Dot-Resume':result['id']})
        self.assertTrue(more['dot']['resumed'])
        self.assertFalse(self.route.files)
        with contextlib.closing(sqlite3.connect(self.root/'turns.db')) as db:
            self.assertEqual(db.execute('SELECT count(result) FROM jobs').fetchone(),(0,))

    async def test_no_description_downgrade(self):
        b=auto.body([auto.photo(12)])
        headers={'Idempotency-Key':'fixture','X-Dot-Visual-Input':'dot_description'}
        await self.send(b,422,**{**headers,'Idempotency-Key':'no-grant'})
        await self.api.cleanup()
        self.open(description_grant=description.approval(json.dumps(b).encode(),'main','fixture'))
        await self.send(auto.body([auto.images()]),422,**headers)
        await self.send(auto.body([auto.photo(13)]),422,**headers)
        await self.send(b,409,**headers)  # same claim, different payload
        await self.send(auto.body([dict(type='image_url',image_url={'url':'https://example.invalid/x'})]),422,
                        **{**headers,'Idempotency-Key':'remote'})
        await self.send(b,422,**{'Idempotency-Key':'native'})
        self.assertFalse(self.turns)

    async def test_passive_evidence_gate(self):
        # Local contract fixture only; the stock launcher has no trusted probe.
        for i,change in enumerate(({}, {'source':'dom'}, {'child':'other'}, {'turn':'old'},
                                   {'terminal':1}, {'sha256':'wrong'}, {'authenticated':True})):
            await self.api.cleanup()
            child=f'child{i}'
            phases=iter((False,True))
            def probe(**scope):
                terminal=next(phases)
                digest=hashlib.sha256(b'AB' if terminal else b'A').hexdigest()
                event=dict(scope,source='direct-helper',child=child,terminal=terminal,sha256=digest)
                if terminal:event.update(change)
                return event
            self.open(helper_probe=probe)
            self.source([child+'|A',child+'|AB'])
            h={'Idempotency-Key':child}
            b=auto.body('Explain rain',stream=True)
            dot=(await self.send(b,**h))['dot']
            self.assertEqual(dot['direct_helper_stream'],'unverified' if change else 'observed')
            self.assertEqual(dot['stream_source'],'parent-dom')
            self.assertIsNone(dot['confirmed_model'])
            cached=(await self.send(b,**h))['dot']
            self.assertEqual(cached['stream_source'],'cache')
            self.assertEqual(cached['direct_helper_stream'],'unverified')
