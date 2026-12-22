"""Offline scheduler tests; all grants, receipts, data and clocks are synthetic."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import tempfile
import threading
import unittest

from sandbox_next.priority import Claim, Priority, Queue, QueueError, Terminal, describe


class Gate:
    def __init__(self):
        self.denied = set()
        self.result = None

    def allowed(self, ticket, now):
        return ticket.key not in self.denied

    def terminal(self, claim):
        return self.result


class PriorityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.gate = Gate()
        self.now = 10
        Queue.provision(self.directory, enabled=True)
        self.q = self.open()
        self.addCleanup(lambda: self.q.close())

    def open(self):
        return Queue(self.directory, enabled=True, authority=self.gate, clock=lambda: self.now)

    def restart(self):
        self.q.close()
        self.q = self.open()

    def wires(self, name):
        ident = dict(owner="owner1", actor="worker", project="projectA", task=name, revision=3)
        return (dict(ident, operation="observe", path="safe/input"),
                dict(ident, expires=100, operations=["observe"], paths=["safe/input"]))

    def put(self, name, p=0):
        r, g = self.wires(name)
        return self.q.enqueue(r, g, body_sha256=sha256(name.encode()).hexdigest(),
                              priority=Priority(p))

    def end(self, c, outcome="complete"):
        self.gate.result = Terminal(c, outcome, "a"*64)
        self.assertTrue(self.q.reconcile())
        self.gate.result = None

    def test_disabled_default_does_not_create_store(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(QueueError):
                Queue.provision(d)
            with self.assertRaises(QueueError):
                Queue(d, authority=self.gate)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_missing_store_not_recreated(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError):
                Queue(Path(d).resolve(), enabled=True, authority=self.gate)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_provision_cannot_reset_existing_store(self):
        t = self.put("existing")
        with self.assertRaises(FileExistsError):
            Queue.provision(self.directory, enabled=True)
        self.assertEqual(self.q.state(t.key), "queued")

    def test_unsafe_dir_denied(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d).resolve()
            p.chmod(0o755)
            try:
                with self.assertRaises(QueueError):
                    Queue.provision(p, enabled=True)
            finally:
                p.chmod(0o700)

    def test_semantics_and_missing_priority(self):
        self.assertEqual([(v.name, v.value) for v in Priority], [
            ("DIRECT",0), ("TOOL_CONTINUATION",1), ("INTERACTIVE",2),
            ("RADAR",3), ("MEMORY",4), ("ANALYTICS",5)])
        for p in (False, 0, "0", "DIRECT", None):
            with self.subTest(p=p), self.assertRaises(QueueError):
                describe(*self.wires("probe"), priority=p, body_sha256="b"*64)

    def test_one_complete_round_mixed_load_and_fifo(self):
        by_priority = [[self.put(f"c{p}n{i}",p) for i in range(16)] for p in range(6)]
        seen = [[] for _ in Priority]
        observed = []
        for _ in range(32):
            c = self.q.claim()
            p = c.ticket.priority.value
            observed.append(p)
            seen[p].append(c.ticket)
            self.end(c)
        self.assertEqual(observed[:8], [0,1,0,2,0,1,0,3])
        self.assertEqual(list(map(len,seen)), [16,8,4,2,1,1])
        for p, group in enumerate(seen):
            self.assertEqual(group, by_priority[p][:len(group)])

    def test_bounded_starvation_with_new_p0_each_turn(self):
        first, second = self.put("first",5), self.put("second",5)
        when = {}
        for i in range(1,65):
            self.put(f"fresh{i}")
            c = self.q.claim()
            when[c.ticket] = i
            self.end(c)
            if second in when:
                break
        self.assertIn(first, when)
        self.assertIn(second, when)
        self.assertLessEqual(when[first], 32)
        self.assertGreater(when[second],when[first])
        self.assertLessEqual(when[second]-when[first], 32)

    def test_only_one_class_is_work_conserving(self):
        a,b = self.put("a",5),self.put("b",5)
        for t in (a,b):
            c = self.q.claim()
            self.assertEqual(c.ticket,t)
            self.end(c)
        self.assertIsNone(self.q.claim())

    def test_restart_preserves_cursor_and_fifo(self):
        p0 = [self.put(f"d{i}") for i in range(3)]
        p1 = [self.put(f"t{i}",1) for i in range(2)]
        for t in (p0[0],p1[0],p0[1]):
            c = self.q.claim()
            self.assertEqual(c.ticket,t)
            self.end(c)
            self.restart()

    def test_high_priority_never_preempts_active(self):
        a = self.put("slow",5)
        c = self.q.claim()
        b = self.put("fast")
        self.assertFalse(self.q.cancel(a.key))
        self.assertIsNone(self.q.claim())
        self.end(c)
        self.assertEqual(self.q.claim().ticket,b)

    def test_restart_after_claim_is_not_permission_to_retry(self):
        a = self.put("only")
        c = self.q.claim()
        self.restart()
        self.assertEqual(self.put("only"),a)
        self.assertEqual(self.q.state(a.key),"issued")
        self.assertIsNone(self.q.claim())
        self.assertFalse(self.q.reconcile())
        self.end(c)
        self.assertEqual(self.q.state(a.key),"complete")
        self.assertIsNone(self.q.claim())

    def test_unknown_survives_restart_blocks_all_and_dedupes(self):
        t = self.put("a")
        c = self.q.claim()
        self.q.mark_unknown(c)
        self.restart()
        b = self.put("b")
        self.assertEqual(self.put("a"),t)
        self.assertEqual(self.q.state(t.key),"unknown")
        self.assertIsNone(self.q.claim())
        self.assertFalse(self.q.reconcile())
        self.end(c,"failed")
        self.assertEqual(self.q.state(t.key),"failed")
        self.assertEqual(self.q.claim().ticket,b)

    def test_invalid_or_mismatched_terminals_do_not_release(self):
        self.put("a")
        c = self.q.claim()
        self.q.mark_unknown(c)
        other = replace(c, attempt="0"*32 if c.attempt != "0"*32 else "1"*32)
        for r in (False, Terminal(other,"complete","a"*64),
                  Terminal(replace(c,ticket=replace(c.ticket,binding="f"*64)),"complete","a"*64),
                  Terminal(c,"queued","a"*64), Terminal(c,"unknown","a"*64),
                  Terminal(c,"complete","A"*64)):
            with self.subTest(r=r):
                self.gate.result = r
                with self.assertRaises(QueueError):
                    self.q.reconcile()
                self.assertIsNone(self.q.claim())
                self.assertEqual(self.q.state(c.ticket.key),"unknown")

    def test_reconciler_handles_unavailable_receipt_without_stage_change(self):
        t = self.put("pending")
        self.q.claim()
        def fail(_):
            raise OSError("private diagnostic")
        self.gate.terminal = fail
        with self.assertRaisesRegex(QueueError,"terminal evidence unavailable"):
            self.q.reconcile()
        self.assertEqual(self.q.state(t.key),"issued")

    def test_mismatch_and_changed_priority_do_not_overwrite(self):
        self.put("orig",3)
        with self.assertRaises(QueueError):
            self.put("orig",0)
        r,g = self.wires("orig")
        with self.assertRaises(QueueError):
            self.q.enqueue(r,g,priority=Priority.RADAR,body_sha256="a"*64)
        r["revision"] = g["revision"] = 4
        with self.assertRaises(QueueError):
            self.q.enqueue(r,g,priority=Priority.RADAR,body_sha256="a"*64)

    def test_cancelled_task_remains_tombstoned(self):
        t = self.put("a")
        self.assertTrue(self.q.cancel(t.key))
        self.restart()
        self.assertEqual(self.put("a"),t)
        self.assertFalse(self.q.cancel(t.key))
        self.assertEqual(self.q.state(t.key),"cancelled")
        self.assertIsNone(self.q.claim())

    def test_revocation_rechecked_just_before_claim(self):
        t = self.put("a")
        self.gate.denied.add(t.key)
        b = self.put("b")
        self.assertEqual(self.q.claim().ticket,b)
        self.gate.denied.clear()
        self.assertEqual(self.put("a"),t)
        self.assertEqual(self.q.state(t.key),"denied")

    def test_expiry_exclusive_and_clock_clamp_refusal(self):
        t = self.put("a")
        self.now = 9
        with self.assertRaises(QueueError):
            self.q.claim()
        self.now = 100
        self.assertIsNone(self.q.claim())
        self.assertEqual(self.q.state(t.key),"denied")
        with self.assertRaises(QueueError):
            self.put("new")

    def test_ambiguous_authority_never_issues(self):
        t = self.put("a")
        self.gate.allowed = lambda *_: 1
        with self.assertRaises(QueueError):
            self.q.claim()
        self.assertEqual(self.q.state(t.key),"queued")

    def test_invalid_bindings_rejected_before_authority(self):
        cases = [
            ("request","revision",True), ("grant","revision","3"),
            ("grant","actor","other"), ("grant","operations",["other"]),
            ("grant","paths",[]), ("grant","paths",["safe/input","safe/input"]),
            ("request","path","../escape"), ("grant","expires",True),
            ("grant","unexpected",True)]
        for side, field, value in cases:
            r,g = self.wires("probe")
            (r if side == "request" else g)[field] = value
            with self.subTest(field=field,value=value), self.assertRaises(QueueError):
                self.q.enqueue(r,g,priority=Priority.DIRECT,body_sha256="a"*64)
        with self.assertRaises(QueueError):
            self.q.enqueue(*self.wires("probe"),priority=Priority.DIRECT,body_sha256="A"*64)

    def test_two_independent_connections_cannot_double_claim(self):
        self.put("a")
        self.put("b")
        barrier = threading.Barrier(2)
        results, errors = [], []
        def take():
            q = None
            try:
                q = self.open()
                barrier.wait(timeout=3)
                results.append(q.claim())
            except Exception as e:
                errors.append(type(e).__name__)
            finally:
                if q is not None:
                    q.close()
        workers = [threading.Thread(target=take) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=10)
        self.assertFalse(any(w.is_alive() for w in workers))
        self.assertEqual(errors,[])
        self.assertEqual(len(results),2)
        self.assertEqual(sum(type(r) is Claim for r in results),1)


if __name__ == "__main__":
    unittest.main()
