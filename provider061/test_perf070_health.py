"""Loopback doctor with no real provider data; middleware and read-only probes."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
import manage
import performance070 as perf
from transport import Desktop


class Doctor(AioHTTPTestCase):
    async def get_application(self):
        self.seen = []
        self.status = 200
        self.driver = Desktop('sample')
        self.driver.provider_profiles = tuple(manage.MODELS)
        self.driver.probe = self.probe
        self.probes = 0
        async def handler(r):
            self.seen.append((r.path,r.method))
            data = perf.health(self.driver)
            data.update(url='PRIVATE', cookie='PRIVATE', last_error='PRIVATE',
                        last_ms={'history':1.25,'leak':'PRIVATE'}, profiles=['PRIVATE',next(iter(manage.MODELS))])
            return web.json_response(data,status=self.status)
        api = web.Application()
        api.router.add_get('/health',handler)
        manage.instrument(api,self.driver)
        return api

    async def probe(self):
        self.probes += 1
        state = perf.stats(self.driver)
        state.browser = True
        state.ready = True

    async def doctor(self):
        with patch.object(manage, 'port', self.server.port):
            return await asyncio.to_thread(manage.doctor, 'fixture')

    async def test_only_authenticated_local_health_and_allowlisted_fields(self):
        data = await self.doctor()
        self.assertTrue(data['server'])
        self.assertTrue(data['ready'])
        self.assertEqual(self.seen,[('/health','GET')])
        self.assertEqual(self.probes,1)
        self.assertNotIn('PRIVATE',json.dumps(data))
        self.assertEqual(data['last_ms']['history'],1.25)
        self.assertIsNone(data['average_latency_ms'])
        self.assertEqual(data['profiles'],[next(iter(manage.MODELS))])

    async def test_no_redirect_or_model_probe(self):
        self.status = 302
        data = await self.doctor()
        self.assertEqual(len(self.seen),1)
        self.assertFalse(data['ready'])
        self.assertNotIn('PRIVATE',json.dumps(data))

    async def test_local_auth_failure(self):
        self.status = 401
        data = await self.doctor()
        self.assertTrue(data['server'])
        self.assertFalse(data['ready'])
        self.assertEqual(data['last_error'],'unauthorized')

    async def test_server_offline(self):
        with patch('http.client.HTTPConnection.request',side_effect=ConnectionRefusedError('PRIVATE')):
            data = await self.doctor()
        self.assertFalse(data['server'])
        self.assertEqual(data['last_error'],'server_offline')
        self.assertNotIn('PRIVATE',json.dumps(data))

    async def test_pending_crash_fence_and_no_probe_while_sending(self):
        with tempfile.TemporaryDirectory() as root:
            perf.bind_state(self.driver, Path(root))
            perf.begin(self.driver,'tag')
            perf.sending(self.driver)
            self.assertFalse((await self.doctor())['ready'])
            self.assertEqual(self.probes,0)
            perf.finish(self.driver,False,'verify_delivery')
            data = await self.doctor()
            self.assertTrue(data['pending_verification'])
            self.assertFalse(data['ready'])

    async def test_no_cookie_or_private_url_in_diagnostic(self):
        d = Desktop('PRIVATE')
        d.provider_profiles = ['PRIVATE']
        d.url = 'https://example.invalid/PRIVATE'
        d.cookie = 'PRIVATE'
        perf.stats(d).error = 'PRIVATE'
        self.assertNotIn('PRIVATE', json.dumps(perf.health(d)))
