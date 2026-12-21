"""Local Autopilot queue with Windows locks. CREATED is not execution."""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import sqlite3
import time

from .sandbox import wsl_contract
from .win_os import ExclusiveLock, ensure_private_dir


def db_path(root):
    root = ensure_private_dir(root)
    return root / "autopilot.sqlite3"


def connect(root):
    path = db_path(root)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tasks ("
        "id TEXT PRIMARY KEY, project TEXT, goal TEXT, state TEXT, created REAL)"
    )
    conn.commit()
    return conn


def start(root, project, goal):
    root = ensure_private_dir(root)
    lock = ExclusiveLock(Path(root) / "autopilot.lock")
    lock.acquire()
    try:
        conn = connect(root)
        task_id = secrets.token_hex(16)
        conn.execute(
            "INSERT INTO tasks(id, project, goal, state, created) VALUES (?,?,?,?,?)",
            (task_id, project, goal, "CREATED", time.time()),
        )
        conn.commit()
        conn.close()
        return {"task_id": task_id, "state": "CREATED", "executed": False}
    finally:
        lock.release()


def status(root):
    conn = connect(root)
    rows = [dict(zip(("task_id", "project", "state"), row))
            for row in conn.execute("SELECT id, project, state FROM tasks ORDER BY created")]
    conn.close()
    return {"tasks": rows}


def inspect(root, task_id):
    conn = connect(root)
    row = conn.execute("SELECT id, project, goal, state FROM tasks WHERE id=?", (task_id,)).fetchone()
    conn.close()
    if not row:
        raise KeyError("task not found")
    return {"task_id": row[0], "project": row[1], "goal": row[2], "state": row[3], "executed": row[3] != "CREATED"}


def set_state(root, task_id, state):
    allowed = {"PAUSED", "CANCELLED", "CREATED"}
    if state not in allowed:
        raise ValueError("unsupported local transition")
    root = ensure_private_dir(root)
    lock = ExclusiveLock(Path(root) / "autopilot.lock")
    lock.acquire()
    try:
        conn = connect(root)
        cur = conn.execute("UPDATE tasks SET state=? WHERE id=?", (state, task_id))
        conn.commit()
        changed = cur.rowcount
        conn.close()
        if not changed:
            raise KeyError("task not found")
        return inspect(root, task_id)
    finally:
        lock.release()


def run_blocked(root, task_id=None):
    return run_task(root, task_id)


def run_task(root, task_id=None, stage_dir=None, command="python -B -m unittest -q"):
    from .sandbox import execute_task
    contract = wsl_contract()
    if not contract["usable"]:
        return {
            "ok": False,
            "status": "BLOCKED",
            "reason": "Autopilot executor requires WSL2 Linux Docker; host execution is refused",
            "wsl": contract,
            "task_id": task_id,
            "host_execution": False,
        }
    if not stage_dir:
        return {
            "ok": False,
            "status": "BLOCKED",
            "reason": "no staged Linux workspace",
            "task_id": task_id,
            "host_execution": False,
        }
    result = execute_task(stage_dir, command)
    result["task_id"] = task_id
    return result
