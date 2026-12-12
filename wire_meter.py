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
    with sp.Popen(argv, stdin=sp.PIPE, stdout=sp.PIPE) as child:
        def forward():
            nonlocal received
            try:
                while data := os.read(sys.stdin.fileno(), 16384):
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
            while data := os.read(child.stdout.fileno(), 16384):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
                sent += len(data)
            return child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.terminate()
            atomic_json(report, {"mcp_context_bytes": sent, "mcp_request_bytes": received,
                                 "workspace_sha256": hashlib.sha256(os.fsencode(Path(argv[-1]).resolve())).hexdigest(),
                                 "elapsed_seconds": round(time.monotonic() - started, 3)})


if __name__ == "__main__":
    raise SystemExit(relay(Path(sys.argv[1]), sys.argv[2:]))
