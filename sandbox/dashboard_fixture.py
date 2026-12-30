"""Deterministic labeled fixture for both dashboard prototypes and the view-model tests.

Project "calc" comes from the shapes of a real integrate-recipe run; "billing" and "docs-site" are synthetic
states (stale, waiting for the client, ambiguous delivery, offline) that are hard to reach on demand.
"""
import json
import sys
from pathlib import Path

from sandbox.dashboard_model import build

NOW = 1798358000000
MIN = 60000


def _step(id, tid, status, attempts=1, after=(), verified=False, reason='', next='', created=-40, updated=-5,
          blocked_by=()):
    return dict(id=id, task_id=tid, status=status, attempts=attempts, after=list(after), verified=verified,
                reason=reason, next=next, created_ms=NOW + created * MIN, updated_ms=NOW + updated * MIN,
                blocked_by=list(blocked_by), patch_sha256=('ab' * 32) if verified else None)


def documents():
    t = lambda n: f'{n:032x}'
    progresses = {
        t(0xA1): dict(project='calc', complete=True, steps=[
            _step('shout', t(1), 'verified', verified=True, next='Review the export and apply the patch yourself.'),
            _step('mean', t(2), 'verified', verified=True, next='Review the export and apply the patch yourself.'),
            _step('join', t(3), 'verified', after=('shout', 'mean'), verified=True,
                  next='Review the export and apply the patch yourself.')]),
        t(0xB1): dict(project='billing', complete=False, steps=[
            _step('invoice-rounding', t(4), 'verified', attempts=2, verified=True,
                  next='Review the export and apply the patch yourself.'),
            _step('refund-api', t(5), 'working', updated=-31, next='Wait. Use autopilot cancel or pause TASK_ID to stop it.'),
            _step('csv-export', t(6), 'waiting_for_client', attempts=0, reason='The MCP client is not connected.',
                  next='Connect the client with autopilot mcp TASK_ID. Sandbox cannot start a turn of the model.'),
            _step('join', t(7), 'waiting_dependency', attempts=0, after=('invoice-rounding', 'refund-api', 'csv-export'),
                  blocked_by=('refund-api', 'csv-export'), reason='Waits for earlier steps.',
                  next='Finish the earlier steps first.')]),
        t(0xC1): dict(project='docs-site', complete=False, steps=[
            _step('link-check', t(8), 'ambiguous_delivery', reason='Inspect the last attempt and export before retrying.',
                  next='Inspect the last attempt. If nothing should be repeated, cancel. Otherwise use autopilot recover TASK_ID.')]),
    }
    results = {t(1): dict(changed=['calc/text.py', 'tests/test_shout.py'], checks=['units'], grant=dict(actor='worker')),
               t(2): dict(changed=['calc/ops.py', 'tests/test_mean.py'], checks=['units'], grant=dict(actor='worker')),
               t(3): dict(changed=['calc/ops.py', 'calc/text.py', 'tests/test_mean.py', 'tests/test_shout.py'],
                          checks=['units'], grant=dict(actor='integrator')),
               t(4): dict(changed=['billing/rounding.py', 'tests/test_rounding.py'], checks=['units', 'lint'],
                          grant=dict(actor='worker'))}
    status = dict(tasks=[dict(task_id=t(9), project='notes', state='NEEDS_INPUT')])
    return status, progresses, results


def fixture():
    status, progresses, results = documents()
    model = build(status, progresses, results, now_ms=NOW, source='fixture', offline=('docs-site',))
    model['fixture_note'] = 'Labeled fixture. calc mirrors a real recipe run; billing, docs-site and notes are synthetic.'
    return model


if __name__ == '__main__':
    out = json.dumps(fixture(), indent=1)
    (Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / 'prototypes' / 'fixture.json').write_text(out + '\n')
