import os,unittest
from unittest.mock import patch
from test_core import Local
from test_agent_stream import history,turn
import server

class Policy(Local):
    async def test_prefer(self):
        self.assertEqual((await self.post(reasoning_effort='low')).status,400)
        self.assertFalse(self.driver.sent)
        result=await self.ok(reasoning_effort='low',headers={'X-Dot-Reasoning-Policy':'preset'})
        self.assertEqual(result['dot']['requested_effort'],'high')
        self.assertEqual(result['dot']['effort_source'],'preset-override')
        self.assertEqual((await self.post(reasoning_effort='unsupported',headers={'X-Dot-Reasoning-Policy':'preset'})).status,400)

class Guard(unittest.TestCase):
    def test_owner_policy(self):
        with patch.dict(os.environ,DOT_POLL_TOOLS='job'):
            self.assertEqual(len(turn(history(5))['tool_calls']),2)
            with self.assertRaises(server.inputs.InputError):turn(history(12))
            with self.assertRaises(server.inputs.InputError):turn(history(0),(1,1))
        with patch.dict(os.environ,DOT_POLL_TOOLS='tool_call'):
            with self.assertRaises(server.inputs.InputError):turn(history(4))
