"""Line-oriented dashboard, also useful over a slow SSH connection."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import time
import dot

from core import bounded_read, name
import projects
import sessions
import verify


def safe(value):
    return "".join(ch if ch.isprintable() or ch=="\n" else "?" for ch in str(value))


def session(key, stop=False):
    base = Path(os.environ.get("XDG_CONFIG_HOME",Path.home()/".config"))/"dot-sandbox/sessions"/name(key)
    active = json.loads(bounded_read(base/"active.json",8192,owner=os.getuid(),private_file=True))
    label, pid = active["label"],active["pid"]
    if (not re.fullmatch("run-[a-zA-Z0-9_]+",label) or not active["start"] or
            sessions.proc_identity(pid,base/label)!=active["start"]):
        raise ValueError("No matching live tunnel")
    if stop:
        os.killpg(pid,signal.SIGTERM)
        return
    sample = base/"activity.json"
    if sample.exists() and sample.stat().st_mtime >= (base/"active.json").stat().st_mtime:
        activity = json.loads(bounded_read(sample,8192,owner=os.getuid(),private_file=True))
        print("MCP bytes in/out",int(activity["mcp_request_bytes"]),int(activity["mcp_context_bytes"]),
              "last sample",int(time.time()-activity["updated"]),"s ago")
    ids = sp.check_output(["docker","ps","-q","--filter","label=io.dot-sandbox.session="+label],
                          timeout=5,text=True).split()
    if ids and all(re.fullmatch("[0-9a-f]{12,64}",i) for i in ids):
        print(safe(sp.check_output(["docker","stats","--no-stream","--format",
              "{{.CPUPerc}} {{.MemUsage}}",*ids],timeout=8,text=True)))


def main(argv):
    p = argparse.ArgumentParser(prog="dot dashboard")
    p.add_argument("--once",action="store_true")
    a = p.parse_args(argv)
    index = 0
    def run(*cmd):
        sp.run([sys.executable,"-IB",str(projects.ROOT/"dot.py"),*cmd])
    while True:
        keys = sorted(path.stem for path in projects.profiles().glob("*.json") if not path.is_symlink())
        print("╭─ DOT SANDBOX 0.4.0 ───────────────────╮")
        key = keys[index%len(keys)] if keys else None
        for k in keys:
            print("●" if k==key else "○",safe(k),safe(projects.profile(k)["profile"]))
        if key:
            try:
                print("Last MCP measurements",sessions.metrics_file(key)[1]["mcp_context_bytes"],"bytes")
            except (OSError,ValueError,KeyError):
                print("No recorded MCP measurements")
            try:
                session(key)
            except (OSError,ValueError,sp.SubprocessError,KeyError):
                print("No live stats available")
            try:
                task = verify.resolve(key)
                print("Task",safe(task.name))
                print("Snapshots",sum(1 for c in (task/"checkpoints").glob("[!.]*") if c.is_dir()))
                import results
                latest = max(task.glob("result-*"),key=lambda path:path.lstat().st_mtime)
                record, diff, log = results.receipt(task,latest)
                print("Last export",safe(latest.name),"exit",record["test_exit"],
                      "files",sum(l.startswith(b"diff --git ") for l in diff.splitlines()),
                      safe(json.dumps(verify.summary(log))))
            except (OSError,ValueError,dot.SetupError,KeyError):
                print("No readable export receipt")
        if a.once:
            return
        try:
            choice = input("[N]ew [Tab/Enter] next [D]iff [T]ests [H]istory [R]estore [E]xport [S]top [Q]uit > ").strip().lower()
            if choice=="q":
                return
            if choice=="n":
                run("init")
            elif not key or not choice:
                index += 1
            elif choice=="s" and input("Type project to stop: ")==key:
                session(key,True)
            elif choice=="r":
                run("restore",key,input("Checkpoint: "))
            elif choice in ("t","h","e","d"):
                task = verify.resolve(key)
                if choice=="d":
                    import policy
                    work, data = dot.task_data(task)
                    result = dot.docker(work,dot.DIFF.replace("BASELINE",data["baseline"]),
                                        image=dot.image_id(data["image"]))
                    result.check_returncode()
                    policy.patch_scan(result.stdout)
                    print(safe(result.stdout.decode()))
                else:
                    run({"t":"verify","h":"history","e":"export"}[choice],task)
        except (KeyboardInterrupt,EOFError):
            return
        except (OSError,ValueError,sp.SubprocessError,RuntimeError,dot.SetupError) as error:
            print(type(error).__name__, "Check task access and session state.")
