import os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import oc_tail


@unittest.skipUnless(sys.platform == 'linux', 'Linux launcher')
class Lifetime(unittest.TestCase):
    def test_silent_client_killed_without_export(self):
        with tempfile.TemporaryDirectory() as d:
            client = Path(d)/'opencode'
            pid = Path(d)/'pid'
            client.write_text('#!/bin/sh\necho $$ > "$CAPTURE"\nexec sleep 8\n')
            client.chmod(0o700)
            with patch.dict(os.environ, PATH=d+':/usr/bin:/bin', CAPTURE=str(pid)), \
                    patch.object(subprocess,'run') as export:
                self.assertEqual(oc_tail.run(['run','--format','json'],recover=True,first_timeout=1),124)
                export.assert_not_called()
            with self.assertRaises(ProcessLookupError):os.kill(int(pid.read_text()),0)

    def test_normal_client(self):
        with tempfile.TemporaryDirectory() as d:
            client = Path(d)/'opencode'
            client.write_text('#!/bin/sh\nexit 17\n')
            client.chmod(0o700)
            with patch.dict(os.environ, PATH=d+':/usr/bin:/bin'):
                self.assertEqual(oc_tail.run(['run','--format','json'],first_timeout=1),17)

    def test_incomplete_json_line_also_has_a_deadline(self):
        with tempfile.TemporaryDirectory() as d:
            client=Path(d)/'opencode'
            client.write_text('#!/bin/sh\nprintf "{"\nexec sleep 2\n')
            client.chmod(0o700)
            with patch.dict(os.environ,PATH=d+':/usr/bin:/bin'), patch.object(subprocess,'run') as export:
                self.assertEqual(oc_tail.run(['run','--format','json'],recover=True,first_timeout=1),124)
                export.assert_not_called()
