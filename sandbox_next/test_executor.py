import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


class Execution(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = self.base/'state'
        state.mkdir(mode=0o700)
        project = self.base/'source'
        project.mkdir()
        self.source = project/'program.py'
        self.source.write_bytes(b'print(0)\n')
        self.cmd = [sys.executable, '-IB', str(Path(__file__).resolve().parents[1]/'dot.py'), 'projects', str(state)]
        self.call('init')
        revision = self.call('add','app',str(project),'program.py')['revision']
        self.call('grant','app',revision,'worker','job','240','edit-copy','program.py')
        self.args = ['run-copy','app','worker','job','program.py',os.environ.get('DOT_TEST_EXEC_IMAGE','invalid'),hashlib.sha256(b'42\n').hexdigest()]

    def call(self,*args,raw=None,status=0):
        p = subprocess.run(self.cmd+list(args), input=raw, capture_output=True, timeout=35)
        self.assertEqual(p.returncode,status,p.stderr[:150])
        if status:
            self.assertFalse(p.stdout)
            return
        return json.loads(p.stdout)

    def test_source_encoding(self):
        self.call('check-copy','app','worker','job','program.py',
                  raw='# coding: ascii\nprint("é")\n'.encode(),status=2)

    def test_stderr_is_not_stdout(self):
        self.call(*self.args,raw=b'import sys; print(42,file=sys.stderr)\n',status=2)

    def test_queue(self):
        image = os.environ.get('DOT_TEST_EXEC_IMAGE','sha256:'+'1'*64)
        enqueue = ['enqueue',*self.args[1:5],image,self.args[-1]]
        self.call(*enqueue,raw=b'print(42)\n')
        self.call(*enqueue,raw=b'print(42)\n',status=2)
        self.call('export-copy','job',status=2)
        if 'DOT_TEST_EXEC_IMAGE' not in os.environ:
            self.call('revoke','job')
            self.assertEqual(self.call('drain')['blocked'],1)
            self.call('export-copy','job',status=2)
            return
        self.assertEqual(self.call('drain')['done'],1)
        self.assertIn('+print(42)',self.call('export-copy','job')['patch'])
        # A concurrent writer cannot revoke between the authorization and flush.
        import sqlite3
        from unittest.mock import patch
        from sandbox_next import queue_run,registry
        book=registry.Registry(str(self.base/'state'),'uid-'+str(os.geteuid()),
                               sanitizer=lambda *_: True, copy_gate=lambda *_: False)
        observed=[]
        def writer(*args,**kwargs):
            with sqlite3.connect(self.base/'state/registry.sqlite',timeout=0) as db:
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute('BEGIN IMMEDIATE')
            observed.append(kwargs.get('flush'))
        with patch('builtins.print',writer):
            queue_run.command(book,'export-copy',['job'])
        self.assertEqual(observed,[True])
        self.assertEqual(self.call('drain')['done'],0)
        self.call('revoke','job');self.call('export-copy','job',status=2)
        self.assertEqual(self.source.read_bytes(),b'print(0)\n')

    def test_queue_interruption(self):
        if not os.getenv('DOT_TEST_EXEC_IMAGE'):
            self.call('export-copy','unknown',status=2)
            return
        self.call('enqueue',*self.args[1:],raw=b'import time; time.sleep(5); print(42)\n')
        with subprocess.Popen(self.cmd+['drain'],stdout=subprocess.PIPE) as p:
            end = time.monotonic()+12
            while time.monotonic()<end:
                ids=subprocess.check_output(['/usr/bin/docker','ps','--no-trunc','-q','--filter','label=dot.copy.job']).split()
                if ids:
                    break
                time.sleep(.15)
            self.assertTrue(ids)
            p.kill();p.wait(timeout=5)
        self.assertEqual(self.call('drain')['interrupted'],1)
        # Simulate a create completing after the first recovery scan.
        import sqlite3
        with sqlite3.connect(self.base/'state/registry.sqlite') as db:
            token, = db.execute('SELECT token FROM copy_queue').fetchone()
        late = subprocess.check_output(['/usr/bin/docker','create','--pull=never','--network=none',
            '--label','dot.copy.job='+token,self.args[-2],'/bin/true']).strip()
        try:
            self.call('drain')
            self.assertNotIn(late,subprocess.check_output(['/usr/bin/docker','ps','-aq','--no-trunc']).split())
        finally:
            subprocess.run(['/usr/bin/docker','rm',late],capture_output=True)
        self.assertEqual(self.call('drain')['done'],0)
        self.call('export-copy','job',status=2)
        self.assertNotIn(ids[0],subprocess.check_output(['/usr/bin/docker','ps','-aq','--no-trunc']).split())

    def test_bad_image(self):
        self.args[-2] = 'latest'
        self.call(*self.args,raw=b'print(42)\n',status=2)

    def test_runtime(self):
        if not os.getenv('DOT_TEST_EXEC_IMAGE'):
            self.call(*self.args,raw=b'print(42)\n',status=2)
            return
        receipt = self.call(*self.args,raw=b'print(6*7)\n')
        self.assertTrue(receipt['tests_run'])
        self.assertEqual(receipt['stdout_sha256'],self.args[-1])
        self.assertFalse(receipt['execution_authorized'])
        self.assertEqual(self.source.read_bytes(),b'print(0)\n')
        for program in (b'print(43)\n',b'print("x"*70000)\n',b'while True: pass\n',
                        b'import socket; socket.create_connection(("192.0.2.1",443)); print(42)\n',
                        b'open("/x","w"); print(42)\n'):
            self.call(*self.args,raw=program,status=2)
        with subprocess.Popen(self.cmd+self.args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
            p.stdin.write(b'import time; time.sleep(4); print(42)\n');p.stdin.close()
            # Observe the actual candidate in its own container, not just a timer.
            end = time.monotonic()+12
            active = None
            while time.monotonic() < end and p.poll() is None:
                ids = subprocess.check_output(['/usr/bin/docker','--host=unix:///var/run/docker.sock','ps',
                    '--no-trunc','-q','--filter','ancestor='+self.args[-2]]).split()
                if len(ids)==1:
                    if active == ids[0]:
                        break
                    active=ids[0]
                else:
                    active=None
                time.sleep(.6)
            else:
                self.fail('could not observe running copy')
            self.call('revoke','job')
            self.assertEqual(p.wait(timeout=15),2)
            self.assertFalse(p.stdout.read())
            self.assertNotIn(active,subprocess.check_output(['/usr/bin/docker','--host=unix:///var/run/docker.sock','ps','-aq','--no-trunc']).split())
        self.call(*self.args,raw=b'print(42)\n',status=2)
        self.assertEqual(self.source.read_bytes(),b'print(0)\n')
