"""A091: offline legacy Core/CLI contract, independent of production command lists.

Run only in an isolated disposable copy with no network or optional integrations:
python3 -IB -S -m unittest discover -s tests -p 'test_review46_1*.py' -v
The work tree must be writable for scratch directories. No live-service verdict.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
# This list is a fixed compatibility contract, not cli040.HELP from the candidate.
# Future commands are allowed; losing or turning an existing command into a stub isn't.
ROUTES = {
    "init": ("--repo", "--yes", "--mode"),
    "preview": ("--exclude", "--repo"),
    "env": ("auto", "rebuild", "list", "--profile"),
    "verify": ("task",),
    "history": ("task",),
    "restore": ("key", "target"),
    "observe": ("--operator-uid",),
    "handoff": ("task",),
    "dashboard": ("--once",),
    "storage": (),
    "clean": ("--dry-run", "--apply", "--resource"),
    "integrate": ("--output", "--task"),
    "update": ("--from-dir", "--apply"),
    "rollback": ("--apply",),
    "project": ("add", "list"),
    "start": ("--local", "--session", "--accept-failing-baseline"),
    "shell": ("name",),
    "setup": ("--check", "--install-cli"),
    "checkpoint": ("save", "list", "history", "restore"),
    "compare": ("--verify",),
    "branch": (),
    "metrics": ("--session", "--path"),
    "build-env": ("--wheel", "--lock", "--image"),
    "review-fix": ("--finding", "--check-include"),
    "prepare": ("--revision", "--include", "--check-include", "--scoped"),
    "demo": ("target",),
    "connect": ("--session", "--task", "--reconfigure"),
    "workspace": ("target",),
    "export": ("--resume", "--metrics", "--metrics-session"),
    "doctor": ("--version", "NAME_OR_WORKSPACE"),
}


class Scratch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="a091 offline ", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.state = self.tmp / "private state"
        self.config = self.tmp / "config"
        self.env = {
            "HOME": str(self.home),
            "DOT_HOME": str(self.state),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_CACHE_HOME": str(self.tmp / "cache"),
            "TMPDIR": str(self.tmp),
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
            "LC_ALL": "C",
            "COLUMNS": "160",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_TERMINAL_PROMPT": "0",
        }


class LegacyCore(Scratch):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("a091_legacy_core", ROOT / "core.py")
        cls.core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.core)

    def test_legacy_project_names(self):
        for value in ("a", "1", "demo-02", "a" * 48):
            with self.subTest(value=value):
                self.assertEqual(self.core.name(value), value)
        for value in ("", "a" * 49, "-demo", "A", "two words", "a_b", "a\n", 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.core.name(value)

    def test_architecture_aliases_stay_compatible(self):
        for raw, expected in (("x86_64", "amd64"), ("amd64", "amd64"),
                              ("arm64", "arm64"), ("aarch64", "arm64")):
            with self.subTest(arch=raw):
                self.assertEqual(self.core.ARCHES[raw], expected)

    def test_private_directory_is_idempotent(self):
        p = self.tmp / "state"
        self.assertEqual(self.core.private(p), p)
        self.assertEqual(self.core.private(p), p)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode) & 0o077, 0)
        self.assertEqual(p.stat().st_uid, os.getuid())

    def test_json_round_trip_and_replacement(self):
        p = self.tmp / "record.json"
        for value in ({"count": 0, "title": "задача"}, {"items": [None, False, 7]}):
            self.core.atomic_json(p, value)
            self.assertEqual(json.loads(p.read_bytes()), value)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode) & 0o077, 0)
        self.assertEqual(list(self.tmp.glob("*.json")), [p])

    def test_invalid_json_does_not_replace_previous_record(self):
        p = self.tmp / "state.json"
        self.core.atomic_json(p, {"phase": "before"})
        previous = p.read_bytes()
        files = set(self.tmp.iterdir())
        for value, error in ((float("nan"), ValueError), (object(), TypeError)):
            with self.subTest(error=error.__name__):
                with self.assertRaises(error):
                    self.core.atomic_json(p, {"phase": "after", "bad": value})
                self.assertEqual(p.read_bytes(), previous)
                self.assertEqual(set(self.tmp.iterdir()), files)

    def test_read_limit_is_in_bytes_and_is_inclusive(self):
        p = self.tmp / "example.txt"
        data = "тест".encode("utf-8")
        p.write_bytes(data)
        p.chmod(0o600)
        self.assertEqual(self.core.bounded_read(
            p, len(data), owner=os.getuid(), private_file=True), data)
        with self.assertRaises(ValueError):
            self.core.bounded_read(p, len(data) - 1)
        p.write_bytes(b"")
        self.assertEqual(self.core.bounded_read(p, 0), b"")

    def test_lock_contention_and_release_on_exception(self):
        lock = self.tmp / "state.lock"
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            with self.core.locked(lock, wait=False):
                with self.assertRaises(BlockingIOError):
                    with self.core.locked(lock, wait=False):
                        self.fail("double acquisition")
                raise RuntimeError("fixture")
        with self.core.locked(lock, wait=False):
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode) & 0o077, 0)


class LegacyCLI(Scratch):
    def cli(self, *args, expected=0, home=None, launcher=None):
        command = ([sys.executable, "-IB", "-S", str(ROOT / "dot.py")] if launcher is None
                   else ["sh", str(ROOT / launcher)])
        env = self.env.copy()
        if home is not None:
            env["DOT_HOME"] = str(home)
        p = subprocess.run([*command, *map(str, args)], cwd=self.tmp, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", timeout=15, check=False)
        self.assertNotIn("Traceback (most recent call last)", p.stderr)
        self.assertEqual(p.returncode, expected, (args, p.stdout, p.stderr))
        if expected:
            self.assertTrue(p.stderr.strip(), args)
        return p

    def test_both_existing_launchers_match_isolated_python_version(self):
        version = self.cli("--version").stdout.strip()
        self.assertRegex(version, r"^Dot Sandbox \d+\.\d+\.\d+(?:[-+][\w.-]+)?$")
        for alias in ("dot", "dot-sandbox"):
            with self.subTest(alias=alias):
                self.assertEqual(self.cli("--version", launcher=alias).stdout.strip(), version)
        self.assertFalse(self.state.exists())

    def test_all_legacy_names_are_advertised(self):
        output = self.cli("--help").stdout
        for command in ROUTES:
            with self.subTest(command=command):
                self.assertRegex(output, r"(?<![\w-])" + re.escape(command) + r"(?![\w-])")

    def test_dispatched_help_has_legacy_parameters(self):
        for command, options in ROUTES.items():
            with self.subTest(command=command):
                help_text = self.cli(command, "--help").stdout
                self.assertIn("usage:", help_text.lower())
                self.assertRegex(help_text, r"(?<![\w-])" + re.escape(command) + r"(?![\w-])")
                for option in options:
                    self.assertRegex(help_text, r"(?<![\w-])" + re.escape(option) + r"(?![\w-])")
        self.assertFalse(self.state.exists(), "help must not initialize a project")

    def test_non_interactive_invocation_and_usage_errors(self):
        for args in ((), ("not-a-command",), ("project",), ("start",),
                     ("checkpoint", "save"), ("prepare",), ("doctor",)):
            with self.subTest(args=args):
                self.assertIn("usage:", self.cli(*args, expected=2).stderr.lower())

    def test_conflicting_flags_are_not_accepted(self):
        for args in (("export", "empty", "--metrics", "empty", "--metrics-session", "sample"),
                     ("clean", "--apply", "--dry-run")):
            with self.subTest(args=args):
                self.cli(*args, expected=2)
        self.assertFalse(self.state.exists())

    def test_project_list_sorted_and_scoped_to_dot_home(self):
        self.assertEqual(self.cli("project", "list").stdout.strip(), "")
        projects = self.state / "projects"
        self.assertTrue(projects.is_dir())
        for file in ("zeta.json", "alpha.json", "notes.txt"):
            (projects / file).write_text("{}\n", encoding="utf-8")
        other = self.tmp / "other state"
        for launcher in (None, "dot", "dot-sandbox"):
            with self.subTest(launcher=launcher):
                self.assertEqual(self.cli("project", "list", launcher=launcher).stdout.splitlines(),
                                 ["alpha", "zeta"])
        self.assertEqual(self.cli("project", "list", home=other).stdout.strip(), "")
        self.assertEqual(self.cli("project", "list").stdout.splitlines(), ["alpha", "zeta"])

    def test_missing_project_and_invalid_state_do_not_report_success(self):
        self.assertIn("dot-sandbox:", self.cli("start", "absent", "--local", expected=1).stderr)
        obj = self.cli("project", "list", home="relative", expected=1)
        self.assertIn("DOT_HOME", obj.stderr)
        self.assertFalse((self.tmp / "relative").exists())

    def test_profile_listing_is_json_not_an_image_build(self):
        profiles = json.loads(self.cli("env", "list").stdout)
        required = {"base", "python-tests", "pdf-ocr", "python", "telegram",
                    "javascript", "typescript", "frontend", "browser", "fullstack",
                    "go", "rust", "database"}
        self.assertTrue(required.issubset(profiles), required.difference(profiles))
        self.assertTrue(all(isinstance(profiles[profile], str) and profiles[profile]
                            for profile in required))
        self.assertFalse(self.state.exists())

    def test_synthetic_metrics_are_read_only_and_keep_zero(self):
        # Synthetic local receipt: no tunnel, credentials or live client.
        config = self.config / "dot-sandbox"
        config.mkdir(mode=0o700, parents=True)
        path = config / "metrics.json"
        data = {"mcp_context_bytes": 0, "mcp_request_bytes": 7}
        previous = json.dumps(data).encode()
        path.write_bytes(previous)
        path.chmod(0o600)
        self.assertEqual(json.loads(self.cli("metrics").stdout), data)
        self.assertEqual(self.cli("metrics", "--path").stdout.strip(), str(path))
        self.assertEqual(path.read_bytes(), previous)
        path.write_text('{"mcp_context_bytes":0}', encoding="utf-8")
        self.cli("metrics", expected=1)

    def test_local_git_wizard_and_committed_revision_drift(self):
        # Local-only source and test data. No remotes, hooks, checkout execution or daemon.
        repo = self.tmp / "quoted project"
        repo.mkdir()

        def git(*args):
            command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                       "-c", "user.email=offline@example.invalid", *args]
            return subprocess.run(command, cwd=repo, env=self.env, check=True,
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=15).stdout.strip()

        git("init", "--quiet", "--template=")
        (repo / "tool.py").write_text("value = 1\n", encoding="utf-8")
        (repo / "test_tool.py").write_text("def test_value(): pass\n", encoding="utf-8")
        git("add", "tool.py", "test_tool.py")
        git("commit", "-qm", "offline fixture")
        head = git("rev-parse", "HEAD")
        (repo / "untracked.py").write_text("pending = True\n", encoding="utf-8")
        before = git("status", "--porcelain")
        profile = self.state / "projects" / "sample.json"
        self.cli("init", "sample", "--repo", repo, "--yes")
        saved = json.loads(profile.read_bytes())
        self.assertEqual(saved["revision"], head)
        self.assertEqual(saved["mode"], "fix")
        self.assertEqual(saved["include"], ["tool.py"])
        self.assertEqual(saved["editable"], ["tool.py"])
        self.assertEqual(saved["protected"], ["test_tool.py"])
        self.assertIn("untracked.py", self.cli("preview", "sample").stdout)
        self.assertEqual(git("status", "--porcelain"), before)
        self.assertEqual(git("rev-parse", "HEAD"), head)
        original = profile.read_bytes()
        self.cli("init", "sample", "--repo", repo, "--yes", expected=1)
        self.assertEqual(profile.read_bytes(), original)
        (repo / "tool.py").write_text("value = 2\n", encoding="utf-8")
        git("add", "tool.py")
        git("commit", "-qm", "different revision")
        self.assertNotEqual(git("rev-parse", "HEAD"), head)
        self.cli("preview", "sample", expected=1)
        self.assertEqual(profile.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
