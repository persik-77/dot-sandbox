import tempfile
import unittest
from pathlib import Path
from native_mcp074.queue import Queue


class Durable(unittest.TestCase):
    def test_restart_no_replay(self):
        with tempfile.TemporaryDirectory() as root:
            q = Queue(root)
            q.enqueue('first',b'a'); q.enqueue('second',b'b')
            sent=[]
            def fail(task,pin):
                sent.append(task)
                with self.assertRaises(BlockingIOError): q.tick(fail,fail)
                raise TimeoutError
            with self.assertRaises(TimeoutError): q.tick(fail,fail)
            q = Queue(root)
            self.assertEqual(q.tick(fail,lambda *a:None),'unknown')
            self.assertEqual(q.tick(fail,lambda *a:b'recovered'),'verified')
            self.assertEqual(q.enqueue('first',b'a')['state'],'verified')
            with self.assertRaises(ValueError):q.enqueue('first',b'changed')
            flag=Path(root)/'pause'; flag.touch()
            self.assertEqual(q.tick(fail,fail),'paused'); flag.unlink()
            self.assertEqual(q.tick(lambda task,pin:sent.append(task),lambda *a:b'checked'),'verified')
            self.assertEqual(Queue(root).tick(fail,fail),'idle')
            self.assertEqual(sent,['first','second'])
            self.assertTrue(all(x['proof'] for x in q.snapshot()))

    def test_unsafe_root(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root).chmod(0o755)
            with self.assertRaises(ValueError):Queue(root)
