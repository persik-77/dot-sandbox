"""Offline-only recovery tests. Temporary journals and synthetic owner evidence."""
import copy
from dataclasses import replace
import os
import sqlite3
import tempfile
import unittest

from sandbox_next.recovery import Evidence, Journal, Refused, Stage, initialize, sha


class FixtureOwner:
    """Independent fixture controls. Never infer approval from the journal."""
    def __init__(self):
        self.allow = True
        self.stopped = False
        self.approved = None
        self.receipts = {}

    def authorized(self, gr, plan, now):
        return self.allow if (gr, plan) == self.approved else False

    def revoked(self, gr, plan, now):
        return self.stopped if (gr,plan) == self.approved else None

    def evidence(self, ticket):
        return self.receipts.get(ticket)


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=1)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    return db


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = os.path.join(self.tmp.name, "synthetic.db")
        self.owner = FixtureOwner()
        self.g = dict(owner="fixture_owner", actor="tester", project="demo", task="task1",
                      revision="r1", expires=200, operations=["inspect", "check"],
                      paths=["fixture/a.txt"])
        self.ss = (Stage("first","inspect","fixture/a.txt",sha(b"a")),
                   Stage("second","check","fixture/a.txt",sha(b"b")))
        self.now = 100
        self.open_db()
        initialize(self.db, enabled=True)
        self.approve()
        self.j.register(self.g, self.ss)

    def open_db(self):
        self.db = connect(self.file)
        self.addCleanup(self.db.close)
        self.j = Journal(self.db,self.owner,lambda: self.now,enabled=True)

    def approve(self):
        # Independent implementation of the documented canonical binding.
        import hashlib
        import json
        def h(value):
            blob = json.dumps(value, separators=(",", ":"), sort_keys=True,
                              ensure_ascii=False, allow_nan=False).encode("utf-8")
            return hashlib.sha256(blob).hexdigest()
        gr = h(self.g)
        k = h([self.g["owner"],self.g["project"],self.g["task"]])
        rows = [[s.label,s.operation,s.path,s.input_sha256] for s in self.ss]
        self.owner.approved = (gr,h(["recovery-0.8.0/1",k,gr,rows]))

    def view(self):
        return self.j.inspect(self.g,self.ss)

    def take(self, label="first"):
        return self.j.reserve(self.g,self.ss,expected_label=label)

    def finish(self, label="first", data=b"result"):
        return self.j.reconcile(self.g,self.ss,expected_label=label,result_bytes=data)

    def restart(self):
        self.db.close()
        self.open_db()

    def record(self, t, data=b"result"):
        e = Evidence(t,sha(data),self.now)
        self.owner.receipts[t] = e
        return e

    def test_exact_completed_suffix_after_restart(self):
        t = self.take()
        self.record(t)
        self.assertEqual(self.finish(), sha(b"result"))
        self.restart()
        v = self.view()
        self.assertEqual((v.state,v.next_label,v.completed),("ready","second",(sha(b"result"),)))
        t2 = self.take("second")
        self.assertNotEqual(t2.prior,t.prior)
        self.record(t2,b"")
        self.finish("second",b"")
        self.restart()
        self.assertEqual(self.view().state,"complete")
        with self.assertRaises(Refused):
            self.take("second")

    def test_unknown_stays_quarantined_across_reopen(self):
        self.take()
        self.restart()
        self.j.register(self.g,self.ss)
        self.assertEqual(self.view().state,"quarantined")
        for stage in ("first","second"):
            with self.assertRaises(Refused):
                self.take(stage)
        with self.assertRaises(Refused):
            self.finish()
        self.assertIsNone(self.view().next_label)

    def test_crash_after_effect_recover_only_with_independent_result(self):
        t = self.take()
        self.record(t)
        self.restart()
        self.assertEqual(self.view().state,"quarantined")
        self.finish()
        self.assertEqual(self.view().next_label,"second")
        with self.assertRaises(Refused):
            self.finish()

    def test_multiple_connections_do_not_double_reserve(self):
        b = connect(self.file)
        self.addCleanup(b.close)
        j2 = Journal(b,self.owner,lambda:self.now,enabled=True)
        self.take()
        with self.assertRaises(Refused):
            j2.reserve(self.g,self.ss,expected_label="first")

    def test_stale_caller_cannot_reserve_next_stage(self):
        t = self.take()
        self.record(t)
        self.finish()
        with self.assertRaises(Refused):
            self.take("first")
        self.assertEqual(self.view().next_label,"second")

    def test_wrong_result_bytes_leave_unknown(self):
        t = self.take()
        self.record(t)
        with self.assertRaises(Refused):
            self.finish(data=b"different")
        self.assertEqual(self.view().state,"quarantined")

    def test_invalid_result_types_or_oversize(self):
        self.take()
        for data in (bytearray(b"a"),"a",b"z" * (8*1024*1024+1)):
            with self.subTest(kind=type(data)), self.assertRaises(Refused):
                self.finish(data=data)

    def test_receipt_identity_including_prior_nonce_and_index(self):
        t = self.take()
        for fields in ({"workflow":"0"*64},{"plan":"1"*64},{"prior":"2"*64},
                       {"nonce":"3"*64},{"index":1},{"index":False},{"started":99}):
            self.owner.receipts[t] = Evidence(replace(t,**fields),sha(b"result"),100)
            with self.subTest(field=next(iter(fields))),self.assertRaises(Refused):
                self.finish()
        self.assertEqual(self.view().state,"quarantined")

    def test_stale_future_or_malformed_receipt_time(self):
        t = self.take()
        for end in (99,101,True,100.0):
            self.owner.receipts[t] = Evidence(t,sha(b"result"),end)
            with self.assertRaises(Refused):
                self.finish()

    def test_completed_receipt_must_still_validate(self):
        t = self.take()
        self.record(t)
        self.finish()
        self.restart()
        self.owner.receipts.pop(t)
        with self.assertRaises(Refused):
            self.take("second")

    def test_completed_receipt_time_change_is_stale(self):
        t = self.take()
        self.record(t)
        self.finish()
        self.now += 1
        self.record(t)
        with self.assertRaises(Refused):
            self.view()

    def test_revision_and_grant_drift_even_if_now_approved(self):
        for field,value in (("actor","new"),("revision","r2"),("expires",210),
                            ("operations",["inspect","check","future"])):
            old = copy.deepcopy(self.g)
            self.g[field] = value
            self.approve()
            with self.assertRaises(Refused):
                self.j.register(self.g,self.ss)
            self.g = old

    def test_owner_tombstone_survives_restart_and_a_stale_allow(self):
        self.take()
        self.owner.stopped = True
        self.j.record_revocation(self.g,self.ss)
        self.restart()
        self.owner.stopped = False
        with self.assertRaises(Refused):
            self.j.register(self.g,self.ss)
        with self.assertRaises(Refused):
            self.view()

    def test_unauthenticated_stop_cannot_tombstone(self):
        with self.assertRaises(Refused):
            self.j.record_revocation(self.g,self.ss)
        self.assertEqual(self.view().state,"ready")

    def test_live_revocation_precedes_durable_mirror(self):
        self.owner.stopped = True
        with self.assertRaises(Refused):
            self.take()

    def test_expiry_equality_rejected(self):
        self.now = self.g["expires"]
        with self.assertRaises(Refused):
            self.take()

    def test_revocation_and_non_boolean_authority(self):
        for denied in (False,None,1,"yes"):
            self.owner.allow = denied
            with self.assertRaises(Refused):
                self.take()

    def test_approval_is_rechecked_after_restart_and_on_completion(self):
        t = self.take()
        self.record(t)
        self.owner.allow = False
        self.restart()
        with self.assertRaises(Refused):
            self.finish()
        self.owner.allow = True
        self.assertEqual(self.view().state,"quarantined")

    def test_time_cannot_rewind_past_persisted_highwater(self):
        self.now = 115
        self.view()
        self.restart()
        self.now = 114
        with self.assertRaises(Refused):
            self.view()

    def test_changed_plan_digest_blocks_old_task(self):
        self.ss = (replace(self.ss[0],input_sha256=sha(b"changed")),self.ss[1])
        self.approve()
        with self.assertRaises(Refused):
            self.j.register(self.g,self.ss)

    def test_traversal_and_out_of_scope_stages(self):
        for change in ({"path":"../other"},{"path":"/tmp/x"},{"path":"fixture/b"},
                       {"path":"fixture//a.txt"},{"operation":"deploy"},
                       {"input_sha256":"F"*64},{"input_sha256":None}):
            with self.assertRaises(Refused):
                self.j.register(self.g,(replace(self.ss[0],**change),))

    def test_missing_extra_or_duplicate_grant_fields(self):
        g = dict(self.g)
        del g["expires"]
        for invalid in (g,dict(self.g,extra=True),dict(self.g,operations=["check","check"]),
                        dict(self.g,expires=True),dict(self.g,paths=[])):
            with self.assertRaises(Refused):
                self.j.register(invalid,self.ss)

    def test_empty_duplicate_or_reordered_plan(self):
        for ss in ((),(self.ss[0],self.ss[0]),self.ss[::-1]):
            with self.assertRaises(Refused):
                self.j.register(self.g,ss)

    def test_journal_requires_exact_opt_in_and_explicit_initialization(self):
        with self.assertRaises(Refused):
            Journal(self.db,self.owner,lambda:100)
        with self.assertRaises(Refused):
            initialize(self.db,enabled=True)
        path = os.path.join(self.tmp.name,"new.db")
        db = connect(path)
        self.addCleanup(db.close)
        with self.assertRaises(Refused):
            initialize(db)
        jj = Journal(db,self.owner,lambda:100,enabled=True)
        with self.assertRaises(sqlite3.DatabaseError):
            jj.register(self.g,self.ss)

    def test_no_in_memory_or_weakened_durability(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        with self.assertRaises(Refused):
            initialize(db,enabled=True)
        self.db.execute("PRAGMA synchronous=OFF")
        with self.assertRaises(Refused):
            self.take()

    def test_failed_reservation_transaction_does_not_consume_stage(self):
        self.db.execute("CREATE TRIGGER fixture_fail BEFORE INSERT ON rec_steps BEGIN"
                        " SELECT RAISE(ABORT,'fixture fault'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.take()
        self.assertEqual(self.view().next_label,"first")
        self.db.execute("DROP TRIGGER fixture_fail")
        self.take()

    def test_tampered_chain_refused_without_advancing(self):
        t = self.take()
        self.record(t)
        self.finish()
        self.db.execute("UPDATE rec_steps SET prior=?",("0"*64,))
        with self.assertRaises(Refused):
            self.take("second")


if __name__ == "__main__":
    unittest.main()
