"""Automatic snapshots and copy-only recovery."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import sys
import socket
import struct
import threading
import time
import uuid

import checkpoints
import dot
from core import name
from verify import resolve


def reason(count, elapsed):
    if count >= int(os.environ.get("DOT_CHECKPOINT_FILES", "5")):
        return "files"
    if count and elapsed >= int(os.environ.get("DOT_CHECKPOINT_SECONDS", "300")):
        return "interval"


def save(task, label, *, tested=None):
    key = "auto-" + str(time.time_ns()) + "-" + name(label)
    with contextlib.redirect_stdout(sys.stderr):
        checkpoints.snapshot(task, key, tested=tested)
    return key


def history(task):
    work, state = dot.task_data(task)
    root = work.parent / "checkpoints"
    paths = sorted(root.glob("[!.]*"), key=lambda p:p.lstat().st_mtime_ns)
    for i, path in enumerate(paths,1):
        _, _, _, record = checkpoints.resume(task,path.name)
        files = record["files"]
        base = state["baseline_files"]
        yield dict(index=i, name=path.name, timestamp=path.stat().st_mtime,
                   changed=sum(files.get(k)!=base.get(k) for k in files.keys()|base.keys()))


def main(operation, argv):
    p = argparse.ArgumentParser(prog="dot "+operation)
    p.add_argument("task")
    if operation=='observe':
        p.add_argument('--operator-uid',type=int,required=True)
        a=p.parse_args(argv)
        return watch(Path(a.task),a.operator_uid)
    if operation == "restore":
        p.add_argument("key")
        p.add_argument("target", nargs="?", type=Path)
    a = p.parse_args(argv)
    task = resolve(a.task)
    rows = list(history(task))
    if operation == "history":
        print(json.dumps(rows, indent=2))
        return
    key = next((r["name"] for r in rows if a.key in (str(r["index"]),r["name"])), None)
    if not key:
        raise ValueError("Choose an existing checkpoint")
    target = a.target or task.with_name("restored-"+uuid.uuid4().hex[:12])
    checkpoints.restore(task,key,target)
    print("Restored copy:",target)

class Activity:
    """Observe MCP mutation requests without recording parameters."""
    def __init__(self, task, channel=None):
        self.task = task
        self.channel = channel
        self.lock = threading.Lock()
        self.start = time.monotonic()
        self.pending = set()

    def before(self, request):
        params = request.get("params", {})
        if request.get("method") != "tools/call" or params.get("name") not in {
                "apply_patch", "apply_changes", "exec_command", "write_stdin"}:
            return
        args = params.get("arguments", {})
        if len(json.dumps(args)) >= 2048 or len(args.get("changes",[])) >= 5:
            if self.channel is None:
                save(self.task, 'before')
            else:
                self.notify(b'B')
        if request.get('id') is not None:
            if len(self.pending)>=256:
                raise ValueError('Too many outstanding mutation requests')
            self.pending.add(request['id'])

    def after(self,response):
        if response.get('id') not in self.pending or not ('result' in response or 'error' in response):
            return
        self.pending.remove(response['id'])
        if self.channel is not None:
            return self.notify(b'A')
        self.changed()

    def notify(self,event):
        with self.lock:
            self.channel.sendall(event)
            if self.channel.recv(2)!=b'K':
                raise ValueError('Observer rejected event')

    def changed(self):
        work, state = dot.task_data(self.task)
        files = checkpoints.collect(work)
        current = dot.blob_hashes([(Path(n),d,x) for n,(d,x) in files.items()])
        old = getattr(self,"previous",state["baseline_files"])
        n = sum(old.get(k)!=current.get(k) for k in old.keys()|current.keys())
        label = reason(n, time.monotonic()-self.start)
        if label:
            save(self.task,label)
            self.previous = current
            self.start = time.monotonic()


def address(task):
    info=task.stat()
    return f'\0dot-checkpoint-{info.st_dev:x}-{info.st_ino:x}'


def peer_uid(channel):
    return struct.unpack('3i',channel.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]


def attach(task):
    channel=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET)
    try:
        channel.settimeout(10)
        channel.connect(address(task))
        if peer_uid(channel)!=0:
            raise PermissionError('Untrusted checkpoint observer')
        return channel
    except BaseException:
        channel.close()
        raise


def observe_stream(task,channel,uid):
    if peer_uid(channel)!=uid:
        raise PermissionError('Checkpoint peer UID mismatch')
    activity=Activity(task)
    try:
        for _ in range(4096):
            event=channel.recv(2)
            if not event:
                return
            if event==b'B':
                save(task,'before')
            elif event==b'A':
                activity.changed()
            else:
                raise ValueError('Invalid checkpoint event')
            channel.sendall(b'K')
        raise ValueError('Observer event limit reached; restart for a new session')
    finally:
        save(task,'disconnect')


def watch(path,uid):
    from storage import pinned,workspace_lease
    with pinned(path,uid) as task,workspace_lease(dot.protected_workspace(task)):
        with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as listener:
            listener.bind(address(task))
            listener.listen(1)
            print('Checkpoint observer ready for one relay. Stop with Ctrl-C.',flush=True)
            channel,_=listener.accept()
        with channel:
            observe_stream(task,channel,uid)
