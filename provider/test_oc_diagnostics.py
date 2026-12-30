"""Process-boundary fixtures. Never launch an installed OpenCode or a model."""
import io
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import oc_tail
import test_opencode as fixtures


class Diagnostics(unittest.TestCase):
    start: dict
    text: dict
    stop: dict
    doc: dict
    setUp = fixtures.OpenCode.setUp

    def run_fixture(self, parts, rc=0, export_error=None, diagnostics='1'):
        lines = [dict(type=p['type'].replace('-','_'),sessionID='ses_072',part=p) for p in parts]
        raw = b''.join(json.dumps(line).encode()+b'\n' for line in lines)
        output = io.TextIOWrapper(io.BytesIO(),encoding='utf8')
        log = io.StringIO()
        popen = subprocess.Popen
        def fixture(argv, stdout):
            self.assertEqual(argv,['opencode','run','--format','json','PRIVATE'])
            # Controlled EOF + return code from a real pipe, not an actual client.
            script = f'import sys;sys.stdout.buffer.write({raw!r});sys.exit({rc})'
            return popen([sys.executable,'-IBS','-c',script],stdout=stdout,env={})
        with patch.dict(os.environ,{'DOT_OPENCODE_DIAGNOSTICS':diagnostics},clear=True), \
             patch.object(oc_tail.subprocess,'Popen',side_effect=fixture) as launch, \
             patch.object(oc_tail.subprocess,'run',side_effect=export_error) as export, \
             patch('sys.stdout',output),patch('sys.stderr',log):
            export.return_value.stdout = json.dumps(self.doc).encode()
            result = oc_tail.run(['run','--format','json','PRIVATE'],recover=True)
            launch.assert_called_once()
            self.assertEqual(export.call_count,int(bool(parts) and parts[-1]==self.start and rc==0))
            if export.called:self.assertEqual(export.call_args.kwargs['timeout'],30)
            self.assertTrue(output.buffer.getvalue().startswith(raw))
            suffix = output.buffer.getvalue()[len(raw):]
        text = log.getvalue()
        for private in ('PRIVATE','400','ses_072','msg_one','READY'):
            self.assertNotIn(private,text)
        self.assertLess(len(text),1024)
        return result,suffix,text

    def test_empty_child_124_no_export(self):
        rc,tail,log = self.run_fixture([],124)
        self.assertEqual((rc,tail),(124,b''))
        for field in ('spawned','stdout_empty','exit=124','no_replay'):
            self.assertIn(field,log)
        self.assertNotIn('http',log.lower())

    def test_start_then_nonzero_or_export_timeout(self):
        self.start['metadata'] = 'PRIVATE 400'
        for rc,reason in [(124,'exit=124'),(0,'export_timeout')]:
            result,tail,log = self.run_fixture([self.start],rc,subprocess.TimeoutExpired('PRIVATE',30))
            self.assertEqual((result,tail),(rc or 1,b''))
            self.assertIn('step_start',log)
            self.assertIn(reason,log)

    def test_success_terminal_and_opt_in_only(self):
        self.text['text'] = 'PRIVATE 400'
        parts = [self.start,self.text,self.stop]
        self.assertEqual(self.run_fixture(parts,diagnostics=''),(0,b'',''))
        result,tail,log = self.run_fixture(parts)
        self.assertEqual((result,tail),(0,b''))
        for field in ('step_start','text','stop','stdout_eof','exit=0'):
            self.assertIn(field,log)

    def test_only_exact_export_fields(self):
        self.stop['text'] = 'PRIVATE'
        self.text['reason'] = 'PRIVATE'
        self.text['time'] = {'end':'PRIVATE'}
        result,tail,log = self.run_fixture([self.start])
        self.assertNotIn(b'PRIVATE',tail)
        self.assertEqual(result,1)
        self.assertIn('export_rejected',log)
        self.text['time'] = {'end':90}
        result,tail,log = self.run_fixture([self.start])
        self.assertEqual(result,0)
        self.assertNotIn(b'PRIVATE',tail)
        self.assertIn('recovered',log)
