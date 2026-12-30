"""Offline release checks. No install, uninstall mutation or external services."""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install-autopilot.sh"
AUTOPILOT = ROOT / "docs" / "autopilot" / "README.md"
INSTALL = AUTOPILOT.with_name("install.md")
BRIDGE = ROOT / "docs" / "public-bridge" / "README.md"
HERMES = ROOT / "docs" / "hermes-tools" / "README.md"


class LauncherPreview(unittest.TestCase):
    def setUp(self):
        # The suite itself runs in a disposable, merged checkout. Keep fixtures there.
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="install-autopilot fixture ")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.target = self.directory / "dot-sandbox"

    def run_script(self, *args, script=SCRIPT):
        self.assertNotIn("--apply", args)
        result = subprocess.run(
            ["/bin/sh", str(script), *map(str, args)], cwd=self.directory,
            env={"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.directory)},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
        )
        self.assertNotIn(str(self.directory), result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_shell_syntax_help_and_no_bootstrap(self):
        subprocess.run(["/bin/sh", "-n", str(SCRIPT)], cwd=self.directory, check=True, timeout=10)
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--dry-run", result.stdout)
        self.assertIn("--apply", result.stdout)
        script = SCRIPT.read_text(encoding="utf-8")
        header, body = script.split("<<'PY'\n", 1)
        self.assertIn("exec python3 -I -B -S", header)
        self.assertNotRegex(script, r"\b(?:sudo|curl|wget|pip|apt|docker|subprocess|socket|requests)\b")
        ast.parse(body.removesuffix("PY\n"))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_default_and_explicit_preview_leave_empty_prefix(self):
        for flags in ((), ("--dry-run",)):
            with self.subTest(flags=flags):
                result = self.run_script("install", "--prefix", self.directory, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Dry-run:", result.stdout)
                self.assertEqual(list(self.directory.iterdir()), [])
                result = self.run_script("uninstall", "--prefix", self.directory, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Nothing to remove", result.stdout)
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_incomplete_checkout_refused_without_loading_application(self):
        fixture = self.directory / SCRIPT.name
        shutil.copyfile(SCRIPT, fixture)
        result = self.run_script("install", "--prefix", self.directory, script=fixture)
        self.assertEqual(result.returncode, 1)
        self.assertIn("dependency", result.stderr)
        self.assertFalse(self.target.exists())

    def test_required_manifest_and_missing_cli_without_importing(self):
        checkout = self.directory / "fixture checkout"
        checkout.mkdir(mode=0o700)
        fixture = checkout / SCRIPT.name
        shutil.copyfile(SCRIPT, fixture)
        required = (
            "dot-sandbox", "dot.py", "cli.py", "core.py", "policy.py",
            "connect_guide.py", "host_setup/__init__.py", "host_setup/file_review.py",
            *(f"autopilot/{name}.py" for name in (
                "contracts state_guards transitions db_schema db_migrations task_journal stage_attempts action_reservations task_ownership access_rules direct_config state_location goal_parser plan_format workspace_tree job_container direct_share project_runner release commands"
            ).split()),
            "autopilot/runtime/__init__.py", "autopilot/runtime/controls.py",
            "autopilot/runtime/ledger.py", "autopilot/runtime/supervisor.py",
            "autopilot/verification/__init__.py", "autopilot/verification/_schema.py",
            "autopilot/verification/_export.py", "autopilot/verification/_flow.py",
            "autopilot/verification/_patch.py",
        )
        source = SCRIPT.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1]
        tree = ast.parse(source.removesuffix("PY\n"))
        manifest = next(
            node.value for node in tree.body
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "REQUIRED"
                for target in node.targets
            )
        )
        self.assertCountEqual(ast.literal_eval(manifest), required)
        for relative in required:
            member = checkout / relative
            member.parent.mkdir(parents=True, exist_ok=True)
            data = "exit 93\n" if relative == "dot-sandbox" else "raise AssertionError('not an executable fixture')\n"
            member.write_text(data, encoding="utf-8")
        args = ("install", "--prefix", self.directory)
        complete = self.run_script(*args, script=fixture)
        self.assertEqual(complete.returncode, 0, complete.stderr)
        # The manifest comparison checks the full list without spawning a process
        # per file. The real preview proves one representative miss is refused.
        (checkout / "cli.py").unlink()
        result = self.run_script(*args, script=fixture)
        self.assertEqual(result.returncode, 1)
        self.assertIn("dependency", result.stderr)
        self.assertNotIn("Dry-run:", result.stdout)
        self.assertFalse(self.target.exists())

    def test_refuse_ambiguous_or_unbounded_input(self):
        cases = [
            (), ("install",), ("install", "--prefix", "relative"),
            ("install", "--prefix", self.directory / ".." / self.directory.name),
            ("uninstall", "--prefix", self.directory / "missing"),
            ("install", "--prefix", self.directory, "--force"),
            ("install", "--prefix", self.directory, "--dry-run", "--dry-run"),
            ("update", "--prefix", self.directory),
        ]
        for args in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.run_script(*args).returncode, 0)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_unsafe_permissions_and_symlinks_refused(self):
        nested = self.directory / "nested"
        nested.mkdir(mode=0o700)
        link = self.directory / "link"
        link.symlink_to(nested, target_is_directory=True)
        for action in ("install", "uninstall"):
            self.assertEqual(self.run_script(action, "--prefix", link).returncode, 1)
        nested.chmod(0o755)
        self.assertEqual(self.run_script("install", "--prefix", nested).returncode, 1)
        self.assertEqual(list(nested.iterdir()), [])
        self.assertTrue(link.is_symlink())

    def test_preserve_foreign_file_hardlink_and_symlink(self):
        foreign = self.directory / "unrelated"
        foreign.write_bytes(b"not managed\n")
        for kind in ("file", "hardlink", "symlink"):
            with self.subTest(kind=kind):
                if kind == "file":
                    self.target.write_bytes(b"not managed\n")
                    self.target.chmod(0o700)
                elif kind == "hardlink":
                    self.target.hardlink_to(foreign)
                else:
                    self.target.symlink_to(foreign)
                inode = self.target.lstat().st_ino
                for action in ("install", "uninstall"):
                    result = self.run_script(action, "--prefix", self.directory)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(self.target.lstat().st_ino, inode)
                    self.assertEqual(self.target.read_bytes(), b"not managed\n")
                    self.assertEqual(foreign.read_bytes(), b"not managed\n")
                self.target.unlink()


class OperatorGuides(unittest.TestCase):
    def test_local_links_and_english_guides(self):
        index = (ROOT / "README.md").read_text(encoding="utf-8")
        for page in (AUTOPILOT, INSTALL, BRIDGE, HERMES):
            self.assertIn(page.relative_to(ROOT).as_posix(), index)
            content = page.read_text(encoding="utf-8")
            self.assertNotRegex(content, r"[\u0400-\u04ff]")
            for href in re.findall(r"\]\(([^)]+)\)", content):
                target = (page.parent / href.split("#", 1)[0]).resolve()
                self.assertTrue(target.is_relative_to(ROOT))
                self.assertTrue(target.is_file(), href)

    def test_cli_examples_explain_state_and_evidence(self):
        content = AUTOPILOT.read_text(encoding="utf-8")
        for action in "start status inspect pause resume cancel history report".split():
            self.assertIn(f"dot-sandbox autopilot {action}", content)
        for token in ("--goal-file", "--json", "DOT_SANDBOX_AUTOPILOT_ROOT",
                      "CREATED", "NEEDS_INPUT", "CANCELLED", "NOT_RUN", "PASSED"):
            self.assertIn(token, content)
        self.assertIn("| Standard | 2700 | 8 | 2 | 150 | 32 | 256 | 1 |", content)
        guide = INSTALL.read_text(encoding="utf-8")
        for operation in ("install", "uninstall"):
            self.assertIn(f'sh install-autopilot.sh {operation} --prefix "$prefix" --apply', guide)

    def test_optional_integration_examples_are_data_only(self):
        bridge = BRIDGE.read_text(encoding="utf-8")
        hermes = HERMES.read_text(encoding="utf-8")
        for guide in (bridge, hermes):
            self.assertIn("NOT_RUN", guide)
            self.assertIn("off by default", guide)
        self.assertIn("buffered SSE", bridge)
        self.assertIn("[DONE]", bridge)
        example = re.search(r"```python\n(.*?)\n```", bridge, re.S)
        self.assertIsNotNone(example)
        ast.parse(example.group(1))
        request, response = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", hermes, re.S)]
        call, = request["tool_calls"]
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "sample.txt"})
        self.assertEqual(response["role"], "tool")
        self.assertEqual(response["tool_call_id"], call["id"])
