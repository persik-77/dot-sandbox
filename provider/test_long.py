import tempfile,unittest
from pathlib import Path
import long_context as ctx

class Long(unittest.TestCase):
    def test_scoped_retrieval(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);docs=[dict(role='assistant',content='space '*4000+'ref928 GREEN')]
            ctx.update(path,'a'*64,docs)
            self.assertIn('GREEN',str(ctx.search(path,'a'*64,'ref928')))
            self.assertEqual(ctx.search(path,'b'*64,'ref928'),[])
            ctx.update(path,'a'*64,[dict(role='assistant',content='new')])
            self.assertEqual(ctx.search(path,'a'*64,'ref928'),[])
    def test_pin(self):
        items=[dict(role='system',content='no writes'),dict(role='assistant',content='x'*50000),dict(role='user',content='new')]
        short=ctx.reduce_history(items,lambda m:len(str(m)),1000)
        self.assertIn(items[0],short);self.assertEqual(short[-1],items[-1])
        self.assertIsNone(ctx.reduce_history(items,lambda m:len(str(m)),20))

from test_core import Local,user
from unittest.mock import patch
import os

class Wire(Local):
    async def test_local_recall(self):
        msgs=[dict(role='system',content='Keep instructions'),dict(role='assistant',content='word '*8000+'ref930 SECRET930 '+'data '*8000),user('What is ref930?')]
        with patch.dict(os.environ,DOT_LONG_CONTEXT='1'):
            r=await self.post(messages=msgs)
            self.assertEqual(r.status,200)
            self.assertIn('SECRET930',self.driver.sent[0][0]);self.assertIn('Keep instructions',self.driver.sent[0][0])
            self.assertIn('retrieved',(await r.json())['dot'])
        self.assertEqual(len(list(Path(self.tmp.name).glob('context-*.sqlite'))),1)
    async def test_no_store(self):
        with patch.dict(os.environ,DOT_LONG_CONTEXT='1'):
            await self.ok('hello',store=False)
        self.assertFalse(list(Path(self.tmp.name).glob('context-*.sqlite')))
