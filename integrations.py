"""Print opt-in local MCP settings, never alter client configuration."""
import argparse
import json
from pathlib import Path
import sys

import dot
import projects
from core import name
from verify import resolve


def render(client, argv):
    key = {"vscode":"servers","hermes":"mcp_servers","codex":"mcp_servers"}.get(client,"mcpServers")
    server = dict(command=argv[0],args=argv[1:])
    if client in ("vscode","claude"):
        server["type"] = "stdio"
    if client=="codex":
        return "[mcp_servers.dot_sandbox]\n" + "".join(k+" = "+json.dumps(v)+"\n" for k,v in server.items())
    return json.dumps({key:{"dot_sandbox":server}},indent=2)


def main(argv):
    p = argparse.ArgumentParser(prog="dot integrate")
    p.add_argument("client", choices=("dot","hermes","claude","codex","cursor","vscode"))
    p.add_argument("project",nargs="?")
    p.add_argument("--task",type=Path)
    p.add_argument("--output",type=Path)
    a = p.parse_args(argv)
    if a.client=="dot":
        print("Run dot connect or dot start NAME. Verify the random read challenge in ChatGPT.")
        return
    if not a.project:
        p.error("Supply a saved project")
    config = projects.profile(name(a.project))
    command = ["env","DOT_SANDBOX_IMAGE="+config["image"]]
    if config["mode"]=="review":
        import review
        review.selected_snapshot(review.load_profile(config["review_profile"]))
        command += [sys.executable,"-IB",str(projects.ROOT/"review.py"),"serve",config["review_profile"]]
    else:
        task = a.task or resolve(a.project)
        work = dot.protected_workspace(task)
        command += ["sh",str(projects.ROOT/"run.sh"),str(work)]
    output = render(a.client,command)
    if a.output:
        dot.private_write(a.output,output.encode())
    else:
        print(output)
