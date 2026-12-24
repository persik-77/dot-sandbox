"""Private 0.8.0 operator candidate. Load under a distinct module name, never as stdlib operator."""
# A flat candidate PYTHONPATH may be examined during Python's own bootstrap.
# In that case export primitive operators only; never initialize the candidate there.
if __name__ == "operator":
    from _operator import *  # noqa: F403
else:
    from contextlib import contextmanager
    from dataclasses import dataclass
    import hashlib
    import json
    import re
    import sqlite3
    from typing import Callable, Protocol


    class Denied(ValueError):
        """Public errors contain no caller text, paths or source bytes."""


    def need(x):
        if not x:
            raise Denied("operator refused")


    def wire(obj):
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")


    def sha(raw):
        return hashlib.sha256(raw).hexdigest()


    def keys(x, fields):
        need(type(x) is dict and set(x) == set(fields.split()))


    def token(x):
        need(type(x) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", x))
        return x


    def pin(x):
        need(type(x) is str and re.fullmatch("[0-9a-f]{64}", x))
        return x


    def utc(x):
        need(type(x) is int and 0 <= x < 2**63)
        return x


    def rel(x):
        need(type(x) is str and 0 < len(x) <= 1024)
        parts = x.split("/")
        need(len(parts) <= 32)
        for p in parts:
            need(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith("."))
            need(not re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", p.split(".")[0], re.I))
        return x


    def compile_plan(grant, request, evidence):
        """Build the exact owner-review document. This pure function cannot authorize."""
        keys(grant, "owner actor project task revision expires operations paths")
        ident = ("owner", "actor", "project", "task", "revision")
        for k in ident[:-1]:
            token(grant[k])
        pin(grant["revision"])
        utc(grant["expires"])
        ops, paths = grant["operations"], grant["paths"]
        need(type(ops) is list and ops in (["write"], ["read", "write"]))
        need(type(paths) is list and 1 <= len(paths) <= 256)
        need([rel(p) for p in paths] == sorted(set(paths)))
        keys(request, "owner actor project task revision operation path")
        need(all(request[k] == grant[k] and type(request[k]) is str for k in ident))
        need(request["operation"] == "write" and rel(request["path"]) in paths)
        keys(evidence, "target before_sha after_sha patch_sha source_sha tests_sha test_receipt_sha")
        token(evidence["target"])
        for k in ("before_sha", "after_sha", "patch_sha", "source_sha", "tests_sha", "test_receipt_sha"):
            pin(evidence[k])
        need(evidence["before_sha"] != evidence["after_sha"])
        return wire(dict(schema="operator.plan.v1", version="0.8.0", grant=grant,
                         request=request, evidence=evidence))


    @dataclass(frozen=True, slots=True)
    class Witness:
        # Produced only by a trusted owner-side adapter, never deserialized from project output.
        plan_sha: str
        grant_sha: str
        approval_sha: str
        utc_seconds: int
        opted_in: bool
        disposable_copy: bool
        tests_verified: bool
        grant_current: bool
        owner_approved: bool
        unchanged: bool


    @dataclass(frozen=True, slots=True)
    class Receipt:
        plan_sha: str
        target: str
        after_sha: str
        verified: bool


    class Port(Protocol):
        def inspect(self, plan: bytes, /) -> Witness: ...
        def apply_once(self, plan: bytes, approve: Callable[[Witness], None], /) -> Receipt:
            """Under the target/grant lock, call approve with fresh independent facts,
            consume the exact owner approval once, apply the pinned artifact ONLY to
            the isolated disposable copy, verify bytes and return a bound receipt.
            If any control cannot be enforced, do not apply. Never retry internally."""
            ...
        def may_stop(self, owner: str, task: str, /) -> bool: ...


    def _key(owner, task):
        return sha(wire([token(owner), token(task)]))


    def _verified(raw, w):
        need(type(w) is Witness)
        d = json.loads(raw)
        need(w.plan_sha == sha(raw) == w.approval_sha and w.grant_sha == sha(wire(d["grant"])))
        need(utc(w.utc_seconds) < d["grant"]["expires"])
        need(all(v is True for v in (w.opted_in, w.disposable_copy, w.tests_verified,
                                     w.grant_current, w.owner_approved, w.unchanged)))


    class Operator:
        """One trusted private durable SQLite connection per actor/thread, never a project DB."""
        def __init__(self, db: sqlite3.Connection, port: Port, *, enabled=False):
            need(type(db) is sqlite3.Connection and not db.in_transaction)
            need(type(enabled) is bool and type(db.execute("PRAGMA database_list").fetchone()[2]) is str)
            rows = db.execute("PRAGMA database_list").fetchall()
            need(len(rows) == 1 and rows[0][1] == "main" and bool(rows[0][2]))
            need(db.execute("PRAGMA synchronous").fetchone()[0] in (2, 3))
            need(db.execute("PRAGMA journal_mode").fetchone()[0].lower() in ("delete", "persist", "truncate", "wal"))
            self.db, self.port, self.enabled = db, port, enabled

        @contextmanager
        def _tx(self):
            need(not self.db.in_transaction)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

        def initialize(self):
            """Explicit first provisioning only. Reopening an existing journal never calls this."""
            need(self.enabled is True)
            with self._tx():
                need(self.db.execute("SELECT count(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchone()[0] == 0)
                self.db.execute("CREATE TABLE op_task(k TEXT PRIMARY KEY, p BLOB, h TEXT, s TEXT NOT NULL)")
                self.db.execute("CREATE TABLE op_audit(seq INTEGER PRIMARY KEY, k TEXT NOT NULL, event TEXT NOT NULL)")

        def _event(self, k, event):
            self.db.execute("INSERT INTO op_audit(k,event) VALUES(?,?)", (k,event))

        def status(self, owner, task):
            row = self.db.execute("SELECT s FROM op_task WHERE k=?", (_key(owner,task),)).fetchone()
            return row[0] if row else "ABSENT"

        def stage(self, grant: dict, request: dict, evidence: dict) -> str:
            need(self.enabled is True)
            raw = compile_plan(grant, request, evidence)
            d = json.loads(raw)
            k, h = _key(d["grant"]["owner"],d["grant"]["task"]), sha(raw)
            with self._tx():
                row = self.db.execute("SELECT p,h,s FROM op_task WHERE k=?", (k,)).fetchone()
                if row is None:
                    self.db.execute("INSERT INTO op_task VALUES(?,?,?,'PLANNED')",(k,raw,h))
                    self._event(k,"PLANNED")
                    return h
                if row == (raw,h,"PLANNED"):
                    return h
                self._event(k,"DRIFT" if row[1] != h else "REPEAT_DENIED")
            raise Denied("task already bound")

        def stop(self, owner, task):
            k = _key(owner,task)
            with self._tx():
                need(self.port.may_stop(owner,task) is True)
                row = self.db.execute("SELECT s FROM op_task WHERE k=?", (k,)).fetchone()
                if row is None:
                    self.db.execute("INSERT INTO op_task VALUES(?,NULL,NULL,'STOPPED')",(k,))
                elif row[0] == "PLANNED":
                    self.db.execute("UPDATE op_task SET s='STOPPED' WHERE k=?", (k,))
                elif row[0] == "CLAIMED":
                    self.db.execute("UPDATE op_task SET s='QUARANTINED' WHERE k=?", (k,))
                self._event(k,"STOP")

        def apply(self, owner, task, expected_plan_sha):
            need(self.enabled is True)
            k,h = _key(owner,task),pin(expected_plan_sha)
            with self._tx():
                row = self.db.execute("SELECT p,h,s FROM op_task WHERE k=?", (k,)).fetchone()
                need(row is not None and row[2] == "PLANNED")
                raw = row[0]
                need(type(raw) is bytes and sha(raw) == h == row[1])
                d = json.loads(raw)
                need(compile_plan(d["grant"],d["request"],d["evidence"]) == raw)
                need(k == _key(d["grant"]["owner"],d["grant"]["task"]))
                # A mismatch never authorizes switching to a new snapshot/approval.
                try:
                    _verified(raw,self.port.inspect(raw))
                except Exception:
                    self._event(k,"PRECHECK_DENIED")
                    accepted = False
                else:
                    self.db.execute("UPDATE op_task SET s='CLAIMED' WHERE k=?", (k,))
                    self._event(k,"CLAIMED")
                    accepted = True
            need(accepted)
            # Committed claim survives a process exit here. No resume path reissues it.
            with self._tx():
                row = self.db.execute("SELECT s FROM op_task WHERE k=?", (k,)).fetchone()
                need(row == ("CLAIMED",))
                seen = False

                def check(w):
                    nonlocal seen
                    need(not seen)
                    _verified(raw,w)
                    seen = True
                try:
                    receipt = self.port.apply_once(raw,check)
                    need(seen and type(receipt) is Receipt and receipt.verified is True)
                    need((receipt.plan_sha,receipt.target,receipt.after_sha) ==
                         (h,d["evidence"]["target"],d["evidence"]["after_sha"]))
                except Exception:
                    self.db.execute("UPDATE op_task SET s='QUARANTINED' WHERE k=?", (k,))
                    self._event(k,"QUARANTINED")
                    good = False
                else:
                    self.db.execute("UPDATE op_task SET s='APPLIED' WHERE k=?", (k,))
                    self._event(k,"APPLIED")
                    good = True
            need(good)
            return receipt

        def recover(self, owner, task):
            """Read/reconcile internal state only. Unknown effects require external examination."""
            k = _key(owner,task)
            with self._tx():
                if self.db.execute("UPDATE op_task SET s='QUARANTINED' WHERE k=? AND s='CLAIMED'", (k,)).rowcount:
                    self._event(k,"RECOVER_UNKNOWN")
                return self.status(owner,task)

        def history(self, owner, task):
            return tuple(self.db.execute("SELECT seq,event FROM op_audit WHERE k=? ORDER BY seq",
                                         (_key(owner,task),)))
