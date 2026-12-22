"""Offline regression fixtures against the 570b157 provider ledger table contract."""
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from sandbox_next.reconnect import Accepted, Claim, ProviderLedger, Refused, State, Tab


class FakePort:
    def __init__(self):
        self.allowed = True
        self.current = Tab("a"*64, "b"*64)
        self.calls = []
        self.after = None

    def authorized_and_current(self, claim, tab):
        return self.allowed and self.current == tab

    def submit_if_current(self, claim, tab, tag):
        if self.allowed is not True or self.current != tab:
            raise RuntimeError("stale")
        self.calls.append((claim, tab, tag))
        if self.after is not None:
            return self.after(claim, tab)
        return Accepted(claim, tab)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"turns.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE jobs(k TEXT PRIMARY KEY,d TEXT,result TEXT,ts REAL);
            CREATE TABLE dispatch070(k TEXT PRIMARY KEY,scope TEXT NOT NULL,stage TEXT NOT NULL,
                                     attempts INTEGER NOT NULL DEFAULT 0,tag TEXT NOT NULL);
            CREATE TABLE context070(scope TEXT PRIMARY KEY);
        """)
        self.book = ProviderLedger(self.db)
        self.port = FakePort()
        self.tab = self.port.current
        self.claim = Claim("1"*64, "2"*64, "3"*64, "old-key")

    def fresh(self):
        return self.book.admit(self.claim, self.tab, self.port)

    def state(self):
        return self.book.reconcile(self.claim, self.tab)

    def reopen(self):
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.book = ProviderLedger(self.db)
        self.book.recover_exclusive()

    def test_submit_fenced_before_effect(self):
        def observe(claim, tab):
            other = sqlite3.connect(self.path)
            try:
                self.assertEqual(other.execute("SELECT stage,attempts FROM dispatch070").fetchone(),
                                 ("sending", 1))
            finally:
                other.close()
            return Accepted(claim, tab)
        self.port.after = observe
        t = self.fresh()
        self.assertEqual(self.state(), State("queued", 0))
        self.book.submit_once(t, self.port)
        self.assertEqual(self.state(), State("submitted", 1))
        self.assertEqual(len(self.port.calls), 1)
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)

    def test_queued_disconnect(self):
        t = self.fresh()
        self.book.interrupt(t)
        self.book.interrupt(t)
        self.assertEqual(self.state(), State("cancelled", 0))
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)
        with self.assertRaises(Refused):
            self.fresh()
        self.assertFalse(self.port.calls)

    def test_duplicate_key_cannot_regain_ticket(self):
        self.fresh()
        with self.assertRaises(Refused):
            self.fresh()
        self.assertEqual(self.state(), State("queued", 0))

    def test_restart_before_submit(self):
        t = self.fresh()
        self.reopen()
        self.assertEqual(self.state(), State("cancelled", 0))
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)

    def test_crash_in_commit_to_send_gap(self):
        self.fresh()
        # Fixture models a durable sending fence with no transport receipt.
        with self.db:
            self.db.execute("UPDATE dispatch070 SET stage='sending',attempts=1")
            self.db.execute("INSERT INTO context070 VALUES(?)", (self.claim.scope,))
        self.reopen()
        self.assertEqual(self.state(), State("unknown", 1))
        self.assertIsNone(self.db.execute("SELECT 1 FROM context070").fetchone())
        with self.assertRaises(Refused):
            self.fresh()

    def test_restart_after_ack_does_not_resend(self):
        t = self.fresh()
        self.book.submit_once(t, self.port)
        self.reopen()
        self.book.recover_exclusive()
        self.assertEqual(self.state(), State("unknown", 1))
        self.assertEqual(len(self.port.calls), 1)

    def test_unknown_prevents_other_queued_or_fresh_sends(self):
        t = self.fresh()
        b = replace(self.claim, key="4"*64)
        other = self.book.admit(b, self.tab, self.port)
        self.book.submit_once(t, self.port)
        self.book.interrupt(t)
        with self.assertRaises(Refused):
            self.book.submit_once(other, self.port)
        with self.assertRaises(Refused):
            self.book.admit(replace(b,key="5"*64), self.tab, self.port)
        self.assertEqual(len(self.port.calls), 1)

    def test_ack_of_other_request_is_unknown(self):
        self.port.after = lambda claim, tab: Accepted(replace(claim, key="4"*64), tab)
        with self.assertRaises(Refused):
            self.book.submit_once(self.fresh(), self.port)
        self.assertEqual(self.state(), State("unknown", 1))

    def test_ambiguous_exception_not_retried_or_logged(self):
        def failed(claim, tab):
            raise OSError("private body")
        self.port.after = failed
        t = self.fresh()
        with self.assertRaisesRegex(Refused, "^submission uncertain; do not resend$"):
            self.book.submit_once(t, self.port)
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)
        self.assertEqual(len(self.port.calls), 1)

    def test_same_url_new_generation_denied_before_effect(self):
        t = self.fresh()
        self.port.current = replace(self.tab, generation="f"*64)
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)
        self.assertEqual(self.state(), State("cancelled", 0))
        self.assertFalse(self.port.calls)

    def test_tab_changes_at_final_effect_guard(self):
        t = self.fresh()
        submit = self.port.submit_if_current
        def switch(claim, tab, tag):
            self.port.current = replace(tab, generation="c"*64)
            return submit(claim, tab, tag)
        self.port.submit_if_current = switch
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)
        self.assertEqual(self.state(), State("unknown", 1))
        self.assertFalse(self.port.calls)

    def test_stale_reconnect_never_reads_or_writes_result(self):
        self.fresh()
        with self.assertRaises(Refused):
            self.book.reconcile(self.claim, replace(self.tab, target="0"*64))
        self.assertEqual(self.state(), State("queued", 0))

    def test_wrong_digest_or_owner(self):
        self.fresh()
        for bad in (replace(self.claim,digest="0"*64), replace(self.claim,scope="0"*64)):
            with self.subTest(bad=bad):
                with self.assertRaises(Refused):
                    self.book.reconcile(bad, self.tab)
                with self.assertRaises(Refused):
                    self.book.admit(bad, self.tab, self.port)
        self.assertFalse(self.port.calls)

    def test_token_not_stored_in_clear_and_forgery_rejected(self):
        t = self.fresh()
        self.assertNotIn(t.token, repr(t))
        self.assertNotIn(t.token, repr(self.db.execute("SELECT * FROM reconnect075").fetchall()))
        with self.assertRaises(Refused):
            self.book.submit_once(replace(t,token="0"*64), self.port)
        self.assertEqual(self.state(), State("queued", 0))

    def test_none_or_truthy_nonbool_is_not_approval(self):
        for value in (None, 1, "yes", False):
            self.port.authorized_and_current = lambda *a, v=value: v
            with self.assertRaises(Refused):
                self.fresh()
        self.assertIsNone(self.db.execute("SELECT 1 FROM jobs").fetchone())

    def test_authority_failure_is_sanitized_and_unsent(self):
        ticket = self.fresh()
        def missing(*_):
            raise OSError("private diagnostic")
        self.port.authorized_and_current = missing
        with self.assertRaisesRegex(Refused, "^stale tab or authorization$"):
            self.book.submit_once(ticket, self.port)
        self.assertEqual(self.state(), State("cancelled", 0))
        self.assertFalse(self.port.calls)

    def test_revocation_after_queue(self):
        t = self.fresh()
        self.port.allowed = False
        with self.assertRaises(Refused):
            self.book.submit_once(t, self.port)
        self.assertEqual(self.state(), State("cancelled", 0))

    def test_existing_unscoped_legacy_not_adopted(self):
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES(?,?,NULL,0)", (self.claim.legacy,self.claim.digest))
        with self.assertRaises(Refused):
            self.fresh()
        self.assertIsNone(self.db.execute("SELECT 1 FROM dispatch070").fetchone())

    def test_existing_provider_record_not_adopted(self):
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES(?,?,NULL,0)", (self.claim.key,self.claim.digest))
            self.db.execute("INSERT INTO dispatch070 VALUES(?,?,'queued',0,'001122334455')",
                            (self.claim.key,self.claim.scope))
        with self.assertRaises(Refused):
            self.fresh()
        with self.assertRaises(Refused):
            self.state()
        self.book.recover_exclusive()
        self.assertEqual(self.db.execute("SELECT stage FROM dispatch070").fetchone(), ("queued",))

    def test_completed_work_only_observed(self):
        self.book.submit_once(self.fresh(), self.port)
        with self.db:
            self.db.execute("UPDATE dispatch070 SET stage='complete'")
            self.db.execute("UPDATE jobs SET result='private'")
        self.reopen()
        self.assertEqual(self.state(), State("complete",1))
        with self.assertRaises(Refused):
            self.fresh()

    def test_unavailable_schema_durability_and_invalid_attempts_refused(self):
        with sqlite3.connect(":memory:") as empty:
            with self.assertRaises(Refused):
                ProviderLedger(empty)
        self.fresh()
        with self.db:
            self.db.execute("UPDATE dispatch070 SET attempts=2")
        with self.assertRaises(Refused):
            self.state()
        self.db.execute("PRAGMA synchronous=OFF")
        with self.assertRaises(Refused):
            ProviderLedger(self.db)

    def test_no_nested_transaction_or_partial_admission(self):
        self.db.execute("BEGIN")
        try:
            with self.assertRaises(Refused):
                self.fresh()
            self.assertTrue(self.db.in_transaction)
        finally:
            self.db.rollback()
        with self.db:
            self.db.execute("CREATE TRIGGER stop_reconnect BEFORE INSERT ON reconnect075 "
                            "BEGIN SELECT RAISE(ABORT,'injected failure'); END")
        with self.assertRaises(Refused):
            self.fresh()
        self.assertIsNone(self.db.execute("SELECT 1 FROM dispatch070").fetchone())
        self.assertIsNone(self.db.execute("SELECT 1 FROM jobs").fetchone())

    def test_other_writer_observes_admission_and_cannot_reissue(self):
        t = self.fresh()
        peer = sqlite3.connect(self.path)
        try:
            b = ProviderLedger(peer)
            with self.assertRaises(Refused):
                b.admit(self.claim, self.tab, self.port)
            self.book.submit_once(t, self.port)
            with self.assertRaises(Refused):
                b.submit_once(t, self.port)
        finally:
            peer.close()
        self.assertEqual(len(self.port.calls), 1)


if __name__ == "__main__":
    unittest.main()
