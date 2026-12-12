#!/usr/bin/env python3
"""Local 0.3 regressions; no network, Docker or credentials."""
import json
import os
import shutil
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build_env
import checkpoints
import dot
import policy
import projects
import results
import review
import sessions
from core import atomic_json, private
import core
import setup_cli

CLI = [sys.executable, "-I", "-B", str(ROOT / "dot.py")]
REV = [sys.executable, "-I", "-B", str(ROOT / "review.py")]
SOURCES = {
    "src/app.py": "import os\n\ndef greet():\n    return os.name\n\ngreet()\n",
    "src/web.js": "import { x } from './lib';\nexport function greet() {}\ngreet();\n",
    "src/view.ts": "import type { X } from './lib';\nexport interface View {}\nexport const greet = 1;\n",
    "src/main.go": 'package main\nimport "fmt"\nfunc greet() { fmt.Println("hi") }\n',
    "src/tool.rs": "use std::fmt;\npub fn greet() {}\n",
}
PATCH = (b"diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
         b"@@ -1,6 +1,6 @@\n import os\n \n def greet():\n-    return os.name\n+    return 'hi'\n \n greet()\n")


class Local(unittest.TestCase):
    def setUp(self):
        # Default fixtures belong to the test process. Operator tests set their own IDs.
        self.enterContext(patch.dict(os.environ))
        for key in ("SUDO_UID", "SUDO_GID", "SUDO_USER"):
            os.environ.pop(key, None)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="dot-project-ci-")))
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet", "--template=")
        for file, text in {**SOURCES, "tests/check.py": "assert True\n"}.items():
            path = self.repo / file
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        self.git("add", ".")
        self.git("commit", "-qm", "Synthetic source")
        self.revision = self.git("rev-parse", "HEAD")
        self.env = {**os.environ, "DOT_HOME": str(self.base / "home")}

    def git(self, *args):
        return sp.check_output(["git", "-C", str(self.repo), "-c", "user.name=Fixture",
                                "-c", "user.email=fixture@example.invalid", "-c",
                                "commit.gpgsign=false", *args], text=True, timeout=15).strip()

    def cli(self, *args, status=0):
        r = sp.run([*CLI, *map(str, args)], text=True, capture_output=True, env=self.env, timeout=20)
        self.assertEqual(r.returncode, status, r.stderr)
        return r.stdout

    def profile(self, includes=None):
        config = {"repo": str(self.repo), "store": str(self.base / "snapshots"),
                  "include": list(includes or ["src"]), "approved_revision": self.revision}
        dest = self.base / "review.json"
        dest.write_text(json.dumps(config))
        return dest

    def test_project_profile_and_scope_guards(self):
        self.cli("project", "add", "demo", self.repo, "--include", "src/app.py", "--edit",
                 "src/app.py", "--new", "src/new/", "--check-include", "tests/check.py",
                 "--check", "python -I -B /checks/tests/check.py", "--task", "Fix greet")
        self.assertEqual(self.cli("project", "list").strip(), "demo")
        policy.scope_patch(PATCH, {"src/app.py": {}}, ["src/app.py"], ["src/new/"], cwd=self.base)
        for baseline, edit, new in (({"src/app.py": {}}, [], ["src/"]),
                                    ({}, ["src/"], []), ({"src/app.py": {}}, ["src/app.pyx"], [])):
            with self.assertRaises(ValueError):
                policy.scope_patch(PATCH, baseline, edit, new, cwd=self.base)
        if os.getuid() == 0:
            self.cli("start", "demo", "--local")
            tasks = list((self.base / "home/tasks").iterdir())
            self.assertEqual(len(tasks), 1)
            _, manifest = dot.task_data(tasks[0])
            self.assertEqual(manifest["scopes"], {"editable": ["src/app.py"], "new": ["src/new/"]})
            self.assertTrue((tasks[0] / "checks/tests/check.py").is_file())
            self.assertIn("Reproduce", (tasks[0] / "workspace/TASK.md").read_text())

    def test_scope_patch_ignores_nested_host_repo_and_git_environment(self):
        nested = self.repo / "tasks/workspace"
        nested.mkdir(parents=True)
        poison = {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo),
                  "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "apply.ignoreWhitespace",
                  "GIT_CONFIG_VALUE_0": "wrong-value"}
        with patch.dict(os.environ, poison):
            policy.scope_patch(PATCH, {"src/app.py": {}}, ["src/app.py"], [], cwd=nested)
            with self.assertRaisesRegex(ValueError, "outside"):
                policy.scope_patch(PATCH, {"src/app.py": {}}, ["src/elsewhere.py"], [], cwd=nested)

    def test_atomic_json_rejects_bad_temp_bytes(self):
        dest = self.base / "state.json"
        atomic_json(dest, {"version": 1})
        with patch.object(core.json, "dump", side_effect=lambda _, stream, **kw: stream.write("{bad")):
            with self.assertRaises(ValueError):
                atomic_json(dest, {"version": 2})
        self.assertEqual(json.loads(dest.read_text()), {"version": 1})

    def test_workspace_traversal_error_fails_closed(self):
        def walk(*args, **kwargs):
            kwargs["onerror"](PermissionError("synthetic traversal denial"))
            return iter(())
        with patch.object(policy.os, "walk", walk):
            with self.assertRaisesRegex(ValueError, "restore read/traverse permission"):
                policy.workspace(self.repo)

    def test_shell_activation_and_python_fallback(self):
        bin_dir = self.base / "fake-bin"
        bin_dir.mkdir()
        graphviz = bin_dir / "dot"
        graphviz.write_text("#!/bin/sh\nprintf '%s\\n' graphviz-fixture\n")
        graphviz.chmod(0o755)
        old_python = bin_dir / "python3"
        old_python.symlink_to(shutil.which("false"))
        (bin_dir / "python3.11").symlink_to(sys.executable)
        (bin_dir / "dirname").symlink_to(shutil.which("dirname"))
        env = {**self.env, "PATH": str(bin_dir)}
        cli = sp.run(["/bin/sh", str(ROOT / "dot-sandbox"), "--help"], env=env, text=True,
                     capture_output=True, timeout=10)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIn("review-fix", cli.stdout)
        env["PATH"] += os.pathsep + os.defpath
        outside_resolution = shutil.which("dot", path=env["PATH"])
        before = sp.check_output(["/bin/sh", str(graphviz)], env=env, text=True)
        self.assertEqual(before.strip(), "graphviz-fixture")
        profile = self.profile()
        review.update(review.load_profile(profile))
        self.cli("project", "add", "my-bot", self.repo, "--mode", "review", "--include", "src",
                 "--review-profile", profile, "--image", "dot-sandbox:python-tests")
        # Use the actual interactive Bash scope; no global alias or dot binary is modified.
        inside = sp.run([*CLI, "shell"], cwd=self.repo, env=env, input="type -t dot\ndot start my-bot --local\nexit\n",
                        text=True, capture_output=True, timeout=10)
        self.assertEqual(inside.returncode, 0, inside.stderr)
        self.assertIn("function", inside.stdout)
        self.assertIn("DOT_SANDBOX_IMAGE=dot-sandbox:python-tests", inside.stdout)
        self.assertIn("review.py serve", inside.stdout)
        self.assertEqual(shutil.which("dot", path=env["PATH"]), outside_resolution)
        with patch.dict(os.environ, self.env), patch("remote.connect.connect_review") as connect:
            projects.start(SimpleNamespace(name="my-bot", session="review-alt", local=False,
                                           reconfigure=False))
            self.assertEqual(connect.call_args.args[1:4],
                             ("dot-sandbox:python-tests", "review-alt", str(profile)))
        if os.getuid() != 0:
            setup_cli.install_cli(bin_dir)
            with self.assertRaisesRegex(ValueError, "already exists"):
                setup_cli.install_cli(bin_dir)
            self.assertEqual(shutil.which("dot", path=env["PATH"]), outside_resolution)
        self.assertEqual(sp.check_output(["/bin/sh", str(graphviz)], env=env, text=True), before)

    def test_committed_and_reconnect_preflight(self):
        policy.workspace(self.repo)
        candidate = "value = '" + "gh" + "p_" + ("Z" * 36) + "'\n"
        src = self.repo / "src/app.py"
        src.write_text(candidate)
        with self.assertRaisesRegex(ValueError, "preflight refused") as error:
            policy.workspace(self.repo)
        self.assertNotIn(candidate.strip(), str(error.exception))
        self.git("add", "src/app.py")
        self.git("commit", "-qm", "Synthetic forbidden marker")
        src.write_text(SOURCES["src/app.py"])
        with self.assertRaisesRegex(ValueError, "preflight refused"):
            dot.source_files(self.repo, "HEAD", ["src/app.py"])
        with self.assertRaisesRegex(ValueError, "preflight refused"):
            policy.workspace(self.repo)  # Marker exists only in Git objects now.

    def test_five_language_review_and_profile_binding(self):
        (self.repo / "src/settings.py").write_text("ordinary = True\n")
        (self.repo / "src/readme.txt").write_text("unsupported extension\n")
        self.git("add", "src")
        self.git("commit", "-qm", "Synthetic skipped files")
        self.revision = self.git("rev-parse", "HEAD")
        path = self.profile(["src", "missing.py"])
        cfg = review.load_profile(path)
        review.update(cfg)
        snap = review.selected_snapshot(cfg)
        review.update(cfg)
        self.assertEqual(snap, review.selected_snapshot(cfg))
        manifest = json.loads((snap / "manifest.json").read_text())
        self.assertEqual(manifest["missing"], ["missing.py"])
        self.assertEqual({row["path"]: row["reason"] for row in manifest["skipped"]},
                         {"src/settings.py": "excluded_or_invalid_path",
                          "src/readme.txt": "unsupported_source_extension"})
        with self.assertRaisesRegex(ValueError, "exact revision and selection"):
            review.selected_snapshot(review.load_profile(self.profile(["src/app.py"])))
        with self.assertRaisesRegex(ValueError, "exact revision and selection"):
            review.selected_snapshot((cfg[0], cfg[1], cfg[2], "f" * len(self.revision)))
        def req(ident, method, params):
            return {"jsonrpc": "2.0", "id": ident, "method": method, "params": params}
        items = [req(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                      "clientInfo": {"name": "local", "version": "1"}}),
                 {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        for ident, (tool, args) in enumerate((
                ("project_map", {}), ("find_symbol", {"symbol": "greet"}),
                ("find_references", {"symbol": "greet"}), ("get_dependencies", {}),
                ("get_outline", {"path": "src/app.py"}), ("read_file", {"path": "src/app.py", "limit": 2}),
                ("impact_analysis", {"symbol": "greet"}), ("review_coverage", {}),
        ), 2):
            items.append(req(ident, "tools/call", {"name": tool, "arguments": args}))
        wire = "".join(json.dumps(item) + "\n" for item in items)
        run = sp.run([*REV, "--mcp", str(snap)], input=wire, text=True, capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr)
        replies = [json.loads(row) for row in run.stdout.splitlines()][1:]
        outputs = [json.loads(r["result"]["content"][0]["text"]) for r in replies]
        self.assertEqual({r["language"] for r in outputs[0]["entries"]},
                         {"Python", "JavaScript", "TypeScript", "Go", "Rust"})
        self.assertEqual({r["path"] for r in outputs[1]["entries"]}, set(SOURCES))
        self.assertGreaterEqual(len(outputs[2]["entries"]), 5)
        self.assertEqual({r["path"] for r in outputs[3]["entries"]}, set(SOURCES))
        self.assertIn({"path": "src/app.py", "line": 3, "end_line": 4,
                       "name": "greet", "kind": "FunctionDef", "evidence": "python_ast"},
                      outputs[4]["entries"])
        self.assertGreater(len(outputs[6]["entries"]), len(outputs[1]["entries"]))
        coverage = outputs[7]
        self.assertEqual(coverage["entries"][0]["read_ranges"], [[1, 2]])
        self.assertGreater(coverage["mcp_response_bytes_before_this_reply"], coverage["snippet_bytes"])
        self.assertGreaterEqual(coverage["elapsed_seconds"], 0)

    def test_review_fix_validates_handoff_without_staging(self):
        profile = self.profile()
        review.update(review.load_profile(profile))
        args = SimpleNamespace(profile=profile, target=self.base / "new", finding=["src/app.py:4"],
                               task="Fix selected line", check_include=["tests/check.py"],
                               check="python -I -B /checks/tests/check.py",
                               operator_gid=None, image="dot-sandbox:local")
        with patch.object(dot, "stage") as stage:
            projects.review_fix(args)
            self.assertEqual(stage.call_args.args[2], self.revision)
            self.assertIn("src/app.py:4", stage.call_args.args[3])
            self.assertEqual(stage.call_args.kwargs["scopes"], {"editable": ["src/app.py"], "new": []})
            args.finding = ["tests/check.py:1"]
            with self.assertRaisesRegex(ValueError, "approved snapshot"):
                projects.review_fix(args)
            self.assertEqual(stage.call_count, 1)

    @unittest.skipUnless(os.getuid() == 0, "protected task staging requires the host operator's sudo")
    def test_review_fix_checkpoint_and_restore(self):
        path = self.profile()
        review.update(review.load_profile(path))
        task = self.base / "from-review"
        self.cli("review-fix", path, task, "--finding", "src/app.py:4", "--task", "Fix the finding",
                 "--check-include", "tests/check.py", "--check", "python -I -B /checks/tests/check.py")
        work, state = dot.task_data(task)
        self.assertEqual(state["source_commit"], self.revision)
        self.assertEqual(state["scopes"], {"editable": ["src/app.py"], "new": []})
        (work / "src/app.py").write_text("print('candidate')\n")
        (work / "output/PROGRESS.md").write_text("Candidate changed; tests not run.\n")
        checkpoints.snapshot(task, "first")
        self.assertIn('"first"', self.cli("checkpoint", "history", task))
        dest = self.base / "restored"
        checkpoints.restore(task, "first", dest)
        restored, data = dot.task_data(dest)
        self.assertEqual(data["source_commit"], self.revision)
        self.assertEqual(data["request"].splitlines()[0], "Fix the finding")
        self.assertIn("Fix the finding", (restored / "TASK.md").read_text())
        self.assertEqual((restored / "src/app.py").read_text(), "print('candidate')\n")
        self.assertTrue((restored / "output/PROGRESS.md").is_file())
        self.assertTrue((restored / "output/RESUME.md").is_file())
        (work / "src/web.js").write_text("unapproved\n")
        with self.assertRaisesRegex(ValueError, "outside the edit scope"):
            checkpoints.snapshot(task, "bad")

    def test_two_sessions_scoped_recovery_and_lock(self):
        base = private(self.base / "sessions-state")
        one = sessions.state_for(base, "one")
        two = sessions.state_for(base, "two")
        self.assertNotEqual(one, two)
        with sessions.tunnel_guard(base, "synthetic-one"):
            with self.assertRaises(BlockingIOError):
                with sessions.tunnel_guard(base, "synthetic-one"):
                    self.fail("duplicate lock")
            with sessions.tunnel_guard(base, "synthetic-two"):
                pass
        for state, label in ((one, "run-first"), (two, "run-second")):
            directory = private(state / label)
            sessions.journal(state, label, directory)
        removed = []
        sessions.recover(one, removed.append)
        self.assertEqual(removed, ["run-first"])
        self.assertFalse((one / "active.json").exists())
        self.assertTrue((two / "active.json").exists())
        self.assertTrue((two / "run-second").is_dir())
        with sessions.tunnel_guard(base, "dedicated", owner=one):
            pass
        with self.assertRaisesRegex(ValueError, "different local session"):
            with sessions.tunnel_guard(base, "dedicated", owner=two):
                pass

    def test_crashed_wizard_recovers_only_identified_child(self):
        try:
            Path("/proc/self/stat").read_text()
            Path("/proc/self/cmdline").read_bytes()
        except OSError as exc:
            self.skipTest("Linux procfs is unavailable in this sandbox: " + type(exc).__name__)
        base = private(self.base / "recover")
        profile = private(base / "run-crashed")
        other = private(base / "run-other")
        processes = [sp.Popen([sys.executable, "-I", "-B", __file__, "--session-child", "--profile-dir", str(p)],
                               start_new_session=True) for p in (profile, other)]
        def clean():
            for child in processes:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)
        self.addCleanup(clean)
        for child, path in zip(processes, (profile, other)):
            for _ in range(50):
                if sessions.proc_identity(child.pid, path):
                    break
                time.sleep(.02)
            try:
                raw = (Path("/proc") / str(child.pid) / "cmdline").read_bytes()
                group = os.getpgid(child.pid)
            except PermissionError:
                self.skipTest("Sandbox denies observing child process identity")
            self.assertIsNotNone(sessions.proc_identity(child.pid, path),
                                 (child.poll(), group, raw.split(b"\0")[:3]))
        sessions.journal(base, profile.name, profile, processes[0].pid)
        removed = []
        sessions.recover(base, removed.append)
        self.assertNotEqual(processes[0].wait(timeout=8), 0)
        self.assertIsNone(processes[1].poll())
        self.assertEqual(removed, ["run-crashed"])
        self.assertTrue(other.is_dir())

    def test_compare_and_confirmed_branch(self):
        record = {"source_commit": self.revision, "patch_sha256": results.digest(PATCH),
                  "test_exit": 0, "elapsed_seconds": 0.12, "mcp_context_bytes": 233,
                  "check": "same", "image_id": "same", "baseline_files": {"x": "same"},
                  "protected_checks": {"test": "same"}, "verifier_sha256": "same"}
        self.assertTrue(results.comparison([record, dict(record, test_exit=1)])["same_inputs"])
        with self.assertRaisesRegex(ValueError, "identical"):
            results.comparison([record, dict(record, protected_checks={})])
        (self.repo / "src/app.py").write_text("dirty\n")
        with self.assertRaisesRegex(ValueError, "confirm"):
            results.create_branch(self.repo, "trial", "other", record, PATCH)
        branch = results.create_branch(self.repo, "trial", "trial", record, PATCH)
        self.assertEqual(self.git("rev-parse", "trial"), branch)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.revision)
        self.assertEqual((self.repo / "src/app.py").read_text(), "dirty\n")
        self.assertIn("return 'hi'", self.git("show", "trial:src/app.py"))

    @unittest.skipUnless(os.getuid() == 0, "sudo ownership test requires root")
    def test_confirmed_branch_runs_as_operator_under_sudo(self):
        import pwd
        user = pwd.getpwnam("nobody")
        self.base.chmod(0o711)
        for path in (self.repo, *self.repo.rglob("*")):
            os.chown(path, user.pw_uid, user.pw_gid)
        record = {"source_commit": self.revision, "patch_sha256": results.digest(PATCH), "test_exit": 0}
        with patch.dict(os.environ, {"SUDO_UID": str(user.pw_uid), "SUDO_GID": str(user.pw_gid)}):
            commit = results.create_branch(self.repo, "operator-fix", "operator-fix", record, PATCH)
        ref = self.repo / ".git/refs/heads/operator-fix"
        self.assertEqual(ref.stat().st_uid, user.pw_uid)
        self.assertEqual(ref.read_text().strip(), commit)

    def test_dependency_lock_is_exact(self):
        valid = ("demo==1.0 --hash=sha256:" + "a" * 64).encode()
        self.assertTrue(build_env.validated_lock(valid).endswith(b"\n"))
        for bad in (b"-e .", b"demo>=1", b"--index-url https://invalid.example", b"demo==1"):
            with self.assertRaises(ValueError):
                build_env.validated_lock(bad)

    def test_named_metrics_cli(self):
        config = self.base / "xdg"
        base = private(config / "dot-sandbox")
        state = sessions.state_for(base, "my-bot")
        capture = {"mcp_context_bytes": 17, "mcp_request_bytes": 6}
        atomic_json(state / "metrics.json", capture)
        env = {**self.env, "XDG_CONFIG_HOME": str(config)}
        result = sp.run([*CLI, "metrics", "--session", "my-bot"], env=env, text=True,
                        capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), capture)

    def test_real_wire_byte_count(self):
        profile = self.base / "metrics.json"
        result = sp.run([sys.executable, "-I", "-B", str(ROOT / "wire_meter.py"), str(profile),
                         "cat"], input=b"abcd\n", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"abcd\n")
        record = json.loads(profile.read_text())
        self.assertEqual(record["mcp_context_bytes"], 5)
        self.assertEqual(record["mcp_request_bytes"], 5)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--session-child"]:
        time.sleep(20)
    else:
        unittest.main()