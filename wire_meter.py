"""Relay local MCP traffic without outputting content or billable-token estimates."""
import hashlib
import os
from pathlib import Path
import subprocess as sp
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core import atomic_json


def relay(report, argv):
    if not argv:
        return 2
    started, sent, received = time.monotonic(), 0, 0
    last_sample = 0
    workspace_hash = hashlib.sha256(os.fsencode(Path(argv[-1]).resolve())).hexdigest()
    import json
    activity = None
    proof = None
    probe = report.parent/"probe.json"
    if probe.exists():
        from connect_guide import ReadProof
        from core import bounded_read
        proof = ReadProof(**json.loads(bounded_read(probe, 1024, owner=os.getuid(), private_file=True)))
    task = Path(argv[-1]).parent
    if Path(argv[-1]).name == 'workspace' and (task/'task.json').exists():
        from lifecycle import Activity, save, attach
        if os.getuid()==0:
            activity=Activity(task)
        else:
            try:
                activity=Activity(task,attach(task))
            except OSError as exc:
                print('No trusted checkpoint observer; automatic snapshots disabled. '
                      'Ask the administrator to start dot observe before reconnecting:',type(exc).__name__,file=sys.stderr)

    def observe(callback, *args):
        try:
            callback(*args)
        except Exception:
            print('Relay observation failed; check the foreground observer and protected task access.',file=sys.stderr)
    with sp.Popen(argv, stdin=sp.PIPE, stdout=sp.PIPE) as child:
        def forward():
            nonlocal received
            try:
                source = os.fdopen(os.dup(sys.stdin.fileno()),'rb')
                while data := source.readline(4194304):
                    if proof:
                        observe(lambda: proof.ask(json.loads(data)))
                    if activity:
                        observe(lambda: activity.before(json.loads(data)))
                    child.stdin.write(data)
                    child.stdin.flush()
                    received += len(data)
            except BrokenPipeError:
                pass
            finally:
                child.stdin.close()

        thread = threading.Thread(target=forward, daemon=True)
        thread.start()
        try:
            while data := child.stdout.readline(4194304):
                if proof:
                    def check():
                        if proof.accept(json.loads(data)):
                            atomic_json(report.parent/"access.json", {"path":proof.path})
                    observe(check)
                if activity:
                    observe(lambda: activity.after(json.loads(data)))
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
                sent += len(data)
                now = time.monotonic()
                if now-last_sample >= 1:
                    observe(atomic_json,report.with_name("activity.json"),
                            dict(mcp_request_bytes=received,mcp_context_bytes=sent,
                                 workspace_sha256=workspace_hash,updated=time.time(),
                                 elapsed_seconds=round(now-started,3)))
                    last_sample = now
            return child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.terminate()
            if activity:
                if activity.channel is not None:
                    activity.channel.close()
                else:
                    observe(save, task, 'disconnect')
            atomic_json(report, {"mcp_context_bytes": sent, "mcp_request_bytes": received,
                                 "workspace_sha256": hashlib.sha256(os.fsencode(Path(argv[-1]).resolve())).hexdigest(),
                                 "elapsed_seconds": round(time.monotonic() - started, 3)})


if __name__ == "__main__":
    raise SystemExit(relay(Path(sys.argv[1]), sys.argv[2:]))
