"""Static operator-guide and source delivery gates; no target imports or examples run."""
import ast
import json
from pathlib import Path
import posixpath
import re
import sys
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
# Optional read-only source underlay for reviewing a documentation-only patch.
BASE = ROOT
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    BASE = Path(sys.argv[2]).resolve(strict=True)
    del sys.argv[1:3]


def read(name):
    if name.startswith("/") or ".." in name.split("/") or "\\" in name:
        raise ValueError("outside source: " + name)
    for root in (ROOT, BASE):
        path = root / name
        if path.resolve() != path:
            raise ValueError("indirect source: " + name)
        if path.is_file():
            if not path.stat().st_size:
                raise ValueError("empty source: " + name)
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError(name)


def value(source, key):
    node, = [s.value for s in ast.parse(source).body
             if isinstance(s, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == key for t in s.targets)]
    return node


def core_names():
    call = value(read("release_pack.py"), "FILES")
    # Parse the literal only. Never import or evaluate a packer.
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == "frozenset" and len(call.args) == 1
            and isinstance(call.args[0], ast.Call)
            and isinstance(call.args[0].func, ast.Attribute)
            and call.args[0].func.attr == "split" and not call.args[0].args):
        raise ValueError("review the Core allowlist format")
    return ast.literal_eval(call.args[0].func.value).split()


def launcher_names():
    body = read("install-autopilot.sh").split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    return ast.literal_eval(value(body, "REQUIRED"))


class SourceDelivery(unittest.TestCase):
    def assert_sources(self, names):
        for name in sorted(names):
            with self.subTest(path=name):
                data = read(name)
                if name.endswith(".py"):
                    ast.parse(data, filename=name)
                elif name.endswith(".json"):
                    json.loads(data)

    def test_core_allowlist_is_complete_and_separate(self):
        names = core_names()
        expected = set("""
            .dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
            install.sh dot dot-sandbox run.sh remote/connect.py profiles/manifest.json
            profiles/package.json examples/profile-smoke.py examples/demo/README.md
            examples/demo/sums.py examples/demo/test_sums.py examples/fullstack/api.py
            examples/fullstack/test_api.py
        """.split())
        expected.update(f"examples/{project}/{file}" for project in ("react", "fullstack")
                        for file in ("index.html", "package.json", "src/main.jsx"))
        expected.update(f"{m}.py" for m in """
            build_env checkpoints cli compare connect_guide core dashboard dot
            environments handoff init_wizard integrations intelligence lifecycle policy
            projects results review sessions setup_cli smoke storage updater verify wire_meter
        """.split())
        self.assertCountEqual(names, expected)
        self.assert_sources(expected)

    def test_launcher_is_not_a_standalone_distribution(self):
        names = launcher_names()
        shared = {"dot-sandbox", "dot.py", "cli.py", "connect_guide.py", "core.py", "policy.py"}
        self.assertEqual(set(names) & set(core_names()), shared)
        expected = shared | {"host_setup/__init__.py", "host_setup/file_review.py"} | {f"autopilot/{name}.py" for name in """
            contracts state_guards transitions db_schema db_migrations
            task_journal stage_attempts action_reservations task_ownership access_rules
            direct_config state_location goal_parser plan_format workspace_tree
        """.split()}
        expected.update(f"autopilot/{module}.py" for module in """
            job_container direct_share project_runner release commands runtime/__init__ runtime/controls runtime/ledger
            runtime/supervisor verification/__init__ verification/_export verification/_flow
            verification/_patch verification/_schema
        """.split())
        self.assertCountEqual(names, expected)
        self.assert_sources(expected)

    def test_remaining_checkout_modules_and_optional_boundaries(self):
        checkout = {f"autopilot/{name}.py" for name in """
            contracts state_guards transitions db_schema db_migrations
            task_journal stage_attempts action_reservations task_ownership access_rules
            direct_config state_location goal_parser project_inventory source_pin
            project_dependencies plan_format stage_gates target_paths stage_graph
            plan_approval stage_selector executor_contract workspace_tree stage_handoff
            stage_results task_queue sequential_run mcp_adapter tunnel_status
            browser_calibration chat_guard reply_correlation direct_handoff bridge_acceptance
            tool_schemas tool_stream tool_rounds permission_gate
        """.split()}
        checkout.update({"autopilot/personal_bridge.py", "autopilot/hermes_tools.py"})
        self.assert_sources(checkout - set(launcher_names()))
        bridge = tomllib.loads(read("bridge/pyproject.toml"))
        self.assertEqual(bridge["project"]["name"], "dot-sandbox-bridge")
        self.assertEqual(bridge["project"]["dependencies"], [])
        self.assertEqual(bridge["tool"]["setuptools"]["packages"], ["bridge"])
        self.assertEqual(bridge["tool"]["setuptools"]["package-dir"], {"bridge": "."})
        self.assert_sources({"bridge/" + bridge["project"]["readme"],
                             "bridge/__init__.py", "bridge/_service.py", "bridge/_protocol.py"})

    def test_profile_matrix_has_recipes_and_both_architectures(self):
        workflow = read(".github/workflows/release-restore.yml")
        groups = re.findall(r"profiles: '([^']+)'", workflow)
        profiles = [name for group in groups for name in group.split()]
        self.assertCountEqual(profiles, ["base", "python-tests", "pdf-ocr",
                                         *json.loads(read("profiles/manifest.json"))])
        targets = set(re.findall(r"^FROM .* AS (\S+)$", read("Dockerfile"), re.M))
        self.assertFalse(set(profiles) - targets)
        self.assertCountEqual(re.findall(r"arch: (\w+)\}", workflow), ["amd64", "arm64"])


class OperatorGuides(unittest.TestCase):
    def test_checkout_navigation_and_local_links(self):
        self.assertIn("(docs/quickstart.md)", read("README.md"))
        self.assertIn("(README.md)", read("docs/quickstart.md"))
        index = read("docs/README.md")
        for name in ("quickstart.md", "autopilot/README.md", "autopilot/install.md",
                     "public-bridge/README.md", "hermes-tools/README.md", "compatibility.md"):
            self.assertIn("(" + name + ")", index)
        for doc in ("docs/README.md", "docs/quickstart.md"):
            for ref in re.findall(r"\]\(([^)]+)\)", read(doc)):
                path, _, anchor = ref.partition("#")
                name = posixpath.normpath(posixpath.join("docs", path)) if path else doc
                with self.subTest(doc=doc, link=ref):
                    target = read(name)
                    if anchor:
                        headings = re.findall(r"^#+ (.+)$", target, re.M)
                        self.assertIn(anchor, [re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-")
                                               for h in headings])

    def test_first_run_is_private_and_never_uses_an_ambiguous_dot(self):
        page = read("docs/quickstart.md")
        self.assertIn("DOT_SANDBOX_AUTOPILOT_ROOT", page)
        self.assertIn("DOT_HOME", page)
        self.assertNotRegex(page, r"(?m)^\s*(?:sudo )?dot (?:init|start|verify|export) ")
        steps = ["mkdir -m 700", "autopilot status --json", "autopilot start ",
                 "autopilot inspect ", "autopilot history ", "autopilot report "]
        positions = [page.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        for token in ("CREATED", "NEEDS_INPUT", "NOT_RUN", "UNAVAILABLE"):
            self.assertIn(token, page)

    def test_practice_inputs_protected_checks_and_evidence(self):
        page = read("docs/quickstart.md")
        self.assert_sources_for_example(page)
        for token in ("--mode build", "env auto practice --build", "doctor practice",
                      "start practice --local", "sudo sh", 'verify "$T"', 'export "$T"',
                      "changes.patch", "tests.log", "result.json", "exit-only"):
            self.assertIn(token, page)
        self.assertNotIn("--accept-failing-baseline", page)

    def assert_sources_for_example(self, page):
        for file in ("bot.py", "test_bot.py"):
            self.assertIn("examples/python-bot/" + file, page)
            ast.parse(read("examples/python-bot/" + file))


if __name__ == "__main__":
    unittest.main()
