"""Windows equivalents for process-group stop, home resolution, and a real PDF parse."""
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ntboot


class NtCompat(unittest.TestCase):
    def test_stop_tree_only_the_child(self):
        if os.name != 'nt':
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
            try:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=5)
                self.assertIsNotNone(child.returncode)
            finally:
                if child.poll() is None:
                    child.kill()
            return
        ntboot.boot()
        self.assertTrue(hasattr(signal, 'SIGHUP'))
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
        try:
            ntboot.stop_tree(child.pid)
            child.wait(timeout=5)
            self.assertIsNotNone(child.returncode)
            self.assertTrue(os.path.exists(sys.executable))
        finally:
            if child.poll() is None:
                child.kill()

    def test_home_uses_home_when_userprofile_absent(self):
        if os.name != 'nt':
            self.assertEqual(ntboot.user_home(), Path.home())
            return
        with tempfile.TemporaryDirectory() as name:
            env = os.environ.copy()
            env.pop('USERPROFILE', None)
            env['HOME'] = name
            saved = os.environ
            try:
                os.environ = env
                self.assertEqual(ntboot.user_home(), Path(name))
            finally:
                os.environ = saved

    def test_pdf_worker_accepts_synthetic_pdf(self):
        from documents070 import extract
        from test_docs070_pdf import pdf
        result = extract('page.pdf', pdf(['OMEGA 742']))
        self.assertIn('OMEGA', result.get('text', '') + str(result))
