import asyncio
import contextlib
import io
import unittest
from pathlib import Path

from ds011 import client_lab

ROOT = Path(__file__).resolve().parents[2]
WIRED = 'def blocked(self, scope=None)' in (ROOT / 'provider061/core070_state.py').read_text()


class Lab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with contextlib.redirect_stdout(io.StringIO()):
            cls.results = asyncio.run(client_lab.run())
        cls.by = {(r['client'][:6], r['case']): r for r in cls.results}

    def find(self, case, client='hermes'):
        return next(r for r in self.results if r['case'].startswith(case) and r['client'].startswith(client))

    def test_no_contract_failures(self):
        self.assertEqual([r for r in self.results if r['status'] == 'FAIL'], [])

    def test_every_client_shape_completes_a_fresh_tool_loop(self):
        for client in ('hermes', 'opencode', 'cline', 'python'):
            self.assertEqual(self.find('tool call', client)['status'], 'PASS', client)

    def test_true_streaming_is_measured(self):
        found = self.find('streaming')
        self.assertGreater(found['spread_s'], 0.3)

    def test_concurrent_chats_are_serialized_not_mixed(self):
        found = next(r for r in self.results if r['case'].startswith('two concurrent'))
        self.assertTrue(found['serialized'])

    def test_uncertain_delivery_is_never_replayed(self):
        for case in ('timeout before submit', 'uncertain after submit', 'client disconnect'):
            self.assertFalse(self.find(case).get('resent'), case)

    def test_known_gaps_are_visible_until_wiring_closes_them(self):
        gaps = sorted(r['case'] for r in self.results if r['status'] == 'GAP')
        if WIRED:
            self.assertNotIn('unsupported parameter logprobs', gaps)
            self.assertFalse(any(g.startswith('client disconnect') for g in gaps))
        else:
            self.assertIn('unsupported parameter logprobs', gaps)
            self.assertTrue(any(g.startswith('client disconnect') for g in gaps))

    @unittest.skipUnless(WIRED, 'R2 Provider wiring not applied')
    def test_unsupported_parameters_are_refused_without_send(self):
        for case in ('unsupported parameter logprobs', 'unsupported parameter audio'):
            self.assertEqual(self.find(case, 'any')['status'], 'PASS', case)

    @unittest.skipUnless(WIRED, 'R2 Provider wiring not applied')
    def test_disconnect_drains_and_replays_without_resend(self):
        found = self.find('client disconnect mid-turn')
        self.assertEqual(found['status'], 'PASS', found)
        self.assertEqual(found['sent'], 1)
        self.assertTrue(found['queued'])
        self.assertIn('not Dot', client_lab.DOUBLE)


if __name__ == '__main__':
    unittest.main()
