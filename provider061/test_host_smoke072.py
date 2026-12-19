"""Exercise only the owner's marker checks; never execute the printed commands."""
import io
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


smoke = Path(__file__).resolve().parents[1]/'examples/clients071/host_smoke.py'


class Smoke(unittest.TestCase):
    def fixture(self, client, edit=False, extra=''):
        main = runpy.run_path(str(smoke))['main']
        marker = {'hermes':'H072-','opencode':'OC072-','cline':'EDIT072-'}[client]+'a'*16
        with tempfile.TemporaryDirectory() as tmp, patch('tempfile.mkdtemp',return_value=tmp), \
             patch('sys.stdout',io.StringIO()) as log,patch('secrets.token_hex',side_effect=lambda n:'a'*(2*n)), \
             patch.dict('os.environ',{'DOT_LOCAL_API_KEY':'PRIVATE'},clear=True):
            def answer(_):
                path = Path(tmp)/'marker.txt'
                if edit:
                    self.assertEqual(path.read_bytes(),b'CL072-'+b'a'*16+b'\n')
                    path.write_bytes((marker+'\n').encode())
                return marker+extra
            with patch('builtins.input',answer):
                main([client])
            result = log.getvalue()
            self.assertNotIn('PRIVATE',result)
            if client!='hermes':self.assertNotIn(marker,result)
            return result

    def test_owner_commands_and_exact_markers(self):
        for client,needle in [('hermes','custom:dot-thinking'),('opencode','--format json'),('cline','X-Dot-Conversation:')]:
            text = self.fixture(client,client=='cline')
            self.assertIn(needle,text)
            self.assertIn('Marker matched',text)
            if client!='cline':
                command, = [line for line in text.splitlines() if line.startswith('(cd ')]
                subprocess.run(['sh','-n'],input=command,text=True,check=True,timeout=2)

    def test_no_edit_or_extra_output_not_a_pass(self):
        with self.assertRaises(ValueError):self.fixture('cline')
        with self.assertRaises(ValueError):self.fixture('opencode',extra=' ')
