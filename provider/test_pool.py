import asyncio,tempfile,unittest
from pathlib import Path
import provider_pool as pool

class Routes(unittest.IsolatedAsyncioTestCase):
    async def test_reserve_idle_only_for_new_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=pool.Queue(Path(tmp)/'q.db',['a','b'],3)
            self.addCleanup(p.close)
            self.assertEqual(p.pin('old'),'a')
            p.busy.add('a')
            self.assertEqual(p.pin('new'),'b')
            self.assertEqual(p.pin('another'),'b')
            self.assertEqual(p.pin('old'),'a')
            p.busy.add('b')
            with self.assertRaises(pool.Full):p.pin('wait')
            p.busy.remove('a')
            self.assertEqual(p.pin('wait'),'a')

    async def test_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'pool.db'
            p=pool.Queue(path,['alpha','beta'],2)
            a=p.pin('first');b=p.pin('second');self.assertNotEqual(a,b)
            p.online.remove(a);self.assertEqual(p.pin('first'),a)
            self.assertEqual(p.pin('third'),b);p.close()
            p=pool.Queue(path,['beta','alpha'],2);self.assertEqual(p.pin('first'),a);p.close()
    async def test_cancelled_and_overload(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=pool.Queue(Path(tmp)/'pool.db',['a'],2)
            head=p.enter('a','x');pending=p.enter('a','y')
            pending.cancel();p.leave('a',pending)
            self.assertTrue(pending.cancelled());self.assertEqual(p.wait['a'],[])
            next_job=p.enter('a','z');p.leave('a',head)
            await asyncio.wait_for(next_job,.2);p.leave('a',next_job);p.close()

    async def test_fair(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=pool.Queue(Path(tmp)/'pool.db',['a'],3)
            first=p.enter('a','x');await first
            second=p.enter('a','x');third=p.enter('a','y')
            with self.assertRaises(pool.Full):p.enter('a','z')
            p.leave('a',first);self.assertTrue(third.done());self.assertFalse(second.done())
            p.leave('a',third);await second;p.leave('a',second);p.close()

from aiohttp import web
from aiohttp.test_utils import TestServer,TestClient

class Gateway(unittest.IsolatedAsyncioTestCase):
    async def test_context_conflict_not_busy(self):
        app=web.Application()
        async def health(r):return web.json_response(dict(ready=True,authorized=True))
        async def reply(r):return web.json_response(dict(error=dict(code='context_conflict')),status=409)
        app.router.add_get('/health',health);app.router.add_post('/v1/chat/completions',reply)
        server=TestServer(app);await server.start_server();self.addAsyncCleanup(server.close)
        with tempfile.TemporaryDirectory() as tmp:
            nodes={'a':dict(port=server.port,key='a'*48)}
            async with TestClient(TestServer(pool.app(Path(tmp),nodes,{'x':'x'*48}))) as client:
                for name in ('one','two'):
                    r=await client.post('/v1/chat/completions',headers={'Authorization':'Bearer '+'x'*48,'X-Dot-Binding':name},json={})
                    self.assertEqual(r.status,409);await r.read()

    async def test_nodes(self):
        nodes={};seen=[]
        for n in ('a','b'):
            service=web.Application()
            async def health(r):return web.json_response(dict(ready=True,authorized=True))
            async def echo(r,node=n):
                self.assertEqual(r.headers['Authorization'],'Bearer '+node*48)
                seen.append((node,r.headers['X-Dot-Binding'],r.headers.get('X-Dot-User'),r.headers.get('X-Dot-Task'),r.headers.get('X-Stainless-Retry-Count')))
                return web.json_response(dict(node=node))
            service.router.add_get('/health',health);service.router.add_post('/v1/chat/completions',echo)
            server=TestServer(service);await server.start_server();self.addAsyncCleanup(server.close)
            nodes[n]=dict(port=server.port,key=n*48)
        with tempfile.TemporaryDirectory() as tmp:
            async with TestClient(TestServer(pool.app(Path(tmp),nodes,{'x':'x'*48,'y':'y'*48}))) as client:
                for name in ['x','y','x']:
                    r=await client.post('/v1/chat/completions',headers={'Authorization':'Bearer '+name*48,'X-Dot-Binding':'same'},json={})
                    self.assertEqual(r.status,200);await r.read()
                self.assertEqual([x[0] for x in seen],['a','b','a']);self.assertNotEqual(seen[0][1],seen[1][1])
                for u in ['first','second']:
                    hdr={'Authorization':'Bearer '+'x'*48,'X-Dot-Binding':'same','X-Dot-User':u,'X-Dot-Task':'title','X-Stainless-Retry-Count':'1'}
                    r=await client.post('/v1/chat/completions',headers=hdr,json={});await r.read()
                    self.assertEqual(seen[-1][2:],(u,'title','1'))
                self.assertNotEqual(seen[-1][1],seen[-2][1])
                self.assertEqual((await client.get('/health')).status,401)
                report=await (await client.get('/metrics',headers={'Authorization':'Bearer '+'y'*48})).json()
                self.assertEqual(len(report['recent']),1)
                self.assertEqual(report['recent'][0]['status'],200)
                self.assertEqual(report['nodes'][1]['completed'],1)
                self.assertNotIn('same',str(report))
                self.assertNotIn('second',str(report))
