#!/usr/bin/env python3
"""Exercise the local Review and legacy writable runners with disposable source."""
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import unittest

SOURCE_ROOT = Path(os.environ.get(
    "DOT_REVIEW_SOURCE", Path(__file__).resolve().parents[1]
)).resolve()
SOURCE = "def total(a, b):\n    return a - b\n"
FIXED = SOURCE.replace("a - b", "a + b")
UNIT_TEST = """import unittest
from sums import total

class SumTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total(3, 5), 8)
"""
READ_ONLY_TOOLS = {"list_dir", "read_file", "search_text", "project_map", "find_symbol",
                   "find_references", "get_dependencies", "impact_analysis", "get_outline", "review_coverage"}


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=Review Fixture",
         "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
         *args], text=True, timeout=15
    ).strip()


def init(ident, protocol, name):
    return {
        "id": ident, "method": "initialize", "params": {
            "protocolVersion": protocol, "capabilities": {},
            "clientInfo": {"name": name, "version": "1"},
        },
    }


def call(ident, name, arguments):
    return {"id": ident, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}


def tool_payload(result):
    if "structuredContent" in result:
        return result["structuredContent"]
    return json.loads(result["content"][0]["text"])


class ReviewIntegration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="dot-review-ci-")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.review = [sys.executable, "-I", "-B", str(SOURCE_ROOT / "review.py")]

    def repo(self, name):
        repo = self.base / name
        repo.mkdir()
        (repo / "sums.py").write_text(SOURCE, encoding="utf-8")
        (repo / "test_sums.py").write_text(UNIT_TEST, encoding="utf-8")
        (repo / "outside.py").write_text("UNSELECTED = True\n", encoding="utf-8")
        git(repo, "init", "-q")
        git(repo, "add", "sums.py", "test_sums.py", "outside.py")
        git(repo, "commit", "-qm", "Synthetic public Review fixture")
        return repo, git(repo, "rev-parse", "HEAD")

    def exchange(self, argv, messages):
        wire = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
        process = subprocess.run(argv, input=wire, text=True, encoding="utf-8",
                                 capture_output=True, timeout=90)
        self.assertEqual(process.returncode, 0, process.stderr)
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        expected = [m["id"] for m in messages if "id" in m]
        self.assertEqual([r.get("id") for r in responses], expected, process.stdout)
        for response in responses:
            self.assertEqual(response.get("jsonrpc"), "2.0", response)
            self.assertNotEqual("result" in response, "error" in response, response)
        return {r["id"]: r for r in responses}

    def legacy_exchange(self, argv, messages):
        """Wait between writable requests so the RED, patch, GREEN are ordered."""
        with tempfile.TemporaryFile() as logs, subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=logs,
            text=True, encoding="utf-8"
        ) as process:
            try:
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    rows = {}
                    for message in messages:
                        print(json.dumps({"jsonrpc": "2.0", **message}), file=process.stdin,
                              flush=True)
                        if "id" not in message:
                            continue
                        self.assertTrue(ready.select(30), f"No response for {message['id']}")
                        line = process.stdout.readline()
                        if not line:
                            logs.seek(0)
                            self.fail(logs.read().decode("utf-8", errors="replace"))
                        reply = json.loads(line)
                        self.assertEqual(reply.get("jsonrpc"), "2.0")
                        self.assertEqual(reply.get("id"), message["id"], reply)
                        self.assertNotIn("error", reply)
                        rows[reply["id"]] = reply
                process.stdin.close()
                self.assertEqual(process.wait(timeout=15), 0)
                return rows
            finally:
                if process.poll() is None:
                    process.kill()

    def check_review(self, *, docker):
        repo, revision = self.repo("source-repo")
        source = repo / "sums.py"
        source.write_text(FIXED, encoding="utf-8")  # Dirty bytes must not leak.
        store = self.base / "snapshot-store"
        profile = self.base / "profile.json"
        profile.write_text(json.dumps({"repo": str(repo), "store": str(store),
                                       "include": ["sums.py", "test_sums.py"],
                                       "approved_revision": revision}), encoding="utf-8")
        update = subprocess.run([*self.review, "update", str(profile)], text=True,
                                capture_output=True, timeout=30)
        self.assertEqual(update.returncode, 0, update.stderr)
        self.assertIn(revision, update.stdout)

        if docker:
            argv = [*self.review, "serve", str(profile)]
        else:
            snapshot = store / (store / "current").read_text(encoding="ascii").strip()
            argv = [*self.review, "--mcp", str(snapshot)]
        ready = {"method": "notifications/initialized"}
        broken = init(5, "2025-11-25", "malformed")
        broken["params"]["clientInfo"]["version"] = 1  # Must still be a string.
        requests = [
            init(1, "2025-11-25", "discovery"), ready, {"id": 2, "method": "tools/list"},
            init(3, "2025-06-18", "live-client"), ready, {"id": 4, "method": "tools/list"},
            broken,
            call(6, "read_file", {"path": "sums.py"}),
            call(7, "list_dir", {"path": "."}),
            call(8, "search_text", {"path": "sums.py", "query": "return a - b"}),
            call(9, "apply_patch", {"patch": "*** Begin Patch\n*** End Patch"}),
            call(10, "exec_command", {"cmd": "pwd", "workdir": "."}),
            call(11, "read_file", {"path": "outside.py"}),
            call(12, "read_file", {"path": "../source-repo/sums.py"}),
            call(13, "read_file", {"path": str(source)}),
        ]
        rows = self.exchange(argv, requests)
        self.assertEqual(rows[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(rows[3]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(rows[1]["result"]["serverInfo"], rows[3]["result"]["serverInfo"])
        for ident in (2, 4):
            tools = rows[ident]["result"]["tools"]
            self.assertEqual(len(tools), len(READ_ONLY_TOOLS))
            self.assertEqual({tool["name"] for tool in tools}, READ_ONLY_TOOLS)
            for tool in tools:
                annotations = tool["annotations"]
                self.assertEqual(set(annotations), {"readOnlyHint", "openWorldHint"}, tool)
                self.assertIs(annotations["readOnlyHint"], True)
                self.assertIs(annotations["openWorldHint"], False)
        self.assertEqual(rows[5]["error"]["code"], -32602)
        self.assertEqual(rows[5]["error"]["message"], "Invalid initialize params")
        after = tool_payload(rows[6]["result"])
        self.assertEqual(after["content"], SOURCE)
        self.assertEqual(after["revision"], revision)
        self.assertEqual(
            {entry["name"] for entry in tool_payload(rows[7]["result"])["entries"]},
            {"sums.py", "test_sums.py"},
        )
        self.assertEqual(
            [(hit["path"], hit["line"]) for hit in tool_payload(rows[8]["result"])["matches"]],
            [("sums.py", 2)],
        )
        for ident in (9, 10):
            self.assertEqual(rows[ident]["error"]["code"], -32602)
            self.assertEqual(rows[ident]["error"]["message"], "Unknown tool")
        for ident in (11, 12, 13):
            self.assertIs(rows[ident]["result"].get("isError"), True)
        self.assertEqual(source.read_text(encoding="utf-8"), FIXED)

    def test_self_contained_requests(self):
        """MCP 2026-07-28 has no initialize. The first request can already be a tool call."""
        repo, revision = self.repo("self-contained")
        store = self.base / "self-contained-snapshots"
        profile = self.base / "self-contained.json"
        profile.write_text(json.dumps({"repo": str(repo), "store": str(store), "include": ["sums.py"],
                                       "approved_revision": revision}), encoding="utf-8")
        subprocess.run([*self.review, "update", str(profile)], check=True, capture_output=True, timeout=30)
        key = "io.modelcontextprotocol/"

        def modern(message, **changes):
            meta = {key + "protocolVersion": "2026-07-28", key + "clientCapabilities": {}}
            return dict(message, params=dict(message.get("params", {}), _meta=dict(meta, **changes)))
        read = call(1, "read_file", {"path": "sums.py"})
        rows = self.exchange([*self.review, "--mcp", str(store / (store / "current").read_text().strip())], [
            modern(read), modern({"id": 2, "method": "server/discover"}), modern({"id": 3, "method": "tools/list"}),
            modern(dict(read, id=4), **{key + "protocolVersion": "2099-01-01"}),
            modern(dict(read, id=5), **{key + "clientCapabilities": None}), dict(read, id=6)])
        self.assertEqual(tool_payload(rows[1]["result"])["revision"], revision)
        self.assertEqual(rows[2]["result"]["supportedVersions"], ["2026-07-28"])
        self.assertEqual({t["name"] for t in rows[3]["result"]["tools"]}, READ_ONLY_TOOLS)
        self.assertEqual([rows[n]["error"]["code"] for n in (4, 5, 6)], [-32022, -32602, -32002])

    def test_local_rehandshake(self):
        """Fast protocol check; not a substitute for the Docker test."""
        self.check_review(docker=False)

    def test_docker_review_rehandshake(self):
        """Real public serve entry point with two handshakes in one container."""
        self.check_review(docker=True)

    def test_docker_legacy_writable(self):
        repo, _ = self.repo("writable-copy")
        if os.geteuid() == 0:
            for path in (repo, *repo.rglob("*")):
                os.chown(path, 65532, 65532)
        else:
            # Only this disposable fixture is opened up for the container UID.
            repo.chmod(0o777)
            (repo / "sums.py").chmod(0o666)
        patch = ("*** Begin Patch\n*** Update File: sums.py\n@@\n def total(a, b):\n"
                 "-    return a - b\n+    return a + b\n*** End Patch\n")
        command = {"cmd": "python -B -m unittest -q", "workdir": "."}
        requests = [
            init(1, "2025-11-25", "legacy-writable"),
            {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"},
            call(3, "exec_command", command), call(4, "apply_patch", {"patch": patch}),
            call(5, "exec_command", command),
        ]
        rows = self.legacy_exchange(["sh", str(SOURCE_ROOT / "run.sh"), str(repo)], requests)
        tools = {t["name"]: t for t in rows[2]["result"]["tools"]}
        for name in ("apply_patch", "exec_command"):
            self.assertIsNot(tools[name].get("annotations", {}).get("readOnlyHint"), True)
        self.assertEqual(tool_payload(rows[3]["result"])["exit_code"], 1)
        self.assertIn("AssertionError", json.dumps(rows[3]["result"]))
        self.assertFalse(rows[4]["result"].get("isError"), rows[4])
        self.assertEqual((repo / "sums.py").read_text(encoding="utf-8"), FIXED)
        self.assertEqual((repo / "test_sums.py").read_text(encoding="utf-8"), UNIT_TEST)
        self.assertEqual(tool_payload(rows[5]["result"])["exit_code"], 0)
        self.assertIn("Ran 1 test", json.dumps(rows[5]["result"]))


if __name__ == "__main__":
    unittest.main()
