"""Reviewer 6: offline snapshot and local-state checks, not live integrations.

Run only on a disposable copy using unittest discovery. The 31 SHA-256 pins
are the author inventory in previous.md:71-101 for this review only.
A different revision needs its own independent review and fresh pins.
"""
import ast
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest

from autopilot.release import ReleaseError, command

ROOT = Path(__file__).resolve().parents[1]
PINS = {
    "autopilot/release.py": "d2568d7fadae3917ed0e5a1bef014b1747af807ee8fa3fc965e33c73f749775e",
    "bridge/__init__.py": "bd4a33969b3a1fe2972397d178c03b81d5ba8174bb93d7072862efe7cb2e0ac2",
    "bridge/_protocol.py": "53516ae8555ca134cd1f18d8798bd973ac4591674094e18bc1799425222d8c10",
    "bridge/_service.py": "7635f7dc875b5c0c99e92e6e1555254471b47a274d5a0735ba833f1f21c3b0a0",
    "bridge/pyproject.toml": "7c8f396ede5491bf3986fc7ff740a5e77bfe0110f7666aa0802ef5fd7c111521",
    "bridge/README.md": "feb834f322a64581ba1ebd219832a05e1c2836943766a44973a27b94689e4d51",
    "tests/test_bridge46_install.py": "11bc1d83f507312285cb577b84c8edbe4f44380a28db59da5469d77195f1b07a",
    "tests/test_bridge46.py": "8df042bdb3d1d30ae7b6b813c3f5568bb716cf69958d047a31b479e8c36faf2a",
    "autopilot/runtime46/__init__.py": "a71b3babd2e97b2865d1182bef3f998418b1fd27ed676e348ab628864bae63d2",
    "autopilot/runtime46/controls.py": "bd3f5326f45021fb0fe5b5402aa47f3fb89cd1c4adb274a86e72d2df8aee36e6",
    "autopilot/runtime46/ledger.py": "aacc843bca67e54d9632fe9282225c665b359e775fc8798b7a880e1096818cd3",
    "autopilot/runtime46/supervisor.py": "042eb40c6fc9cb4b23ae20b8324d693643698e28bad73698635e694ab9a58a25",
    "tests/test_runtime46.py": "d6e75861d929aabb15dc95b166a09dfc48341968c5ff5bbeba45df03d2230e7f",
    "autopilot/verify46/__init__.py": "a5b197b985a024a44aed646052714f0b54b87a9f522b0e73b83cab0208b61ef0",
    "autopilot/verify46/_export.py": "56415d0af3f950750de47fd29449a0bb59a1774b7001859c7e7476a9cad3d851",
    "autopilot/verify46/_flow.py": "4f78a9f25847bf353c7d568252d32555d57fcf097f057cfdb1865c7da037a025",
    "autopilot/verify46/_patch.py": "1417f4be4d1f5dad236bd32991c956bbdd34bc50a292ea1d0ef1c21535987707",
    "autopilot/verify46/_schema.py": "de3ac99f6fea9fae12ed8bce41ceb65fda34b2493000d8d84f0380d358caf119",
    "tests/test_verify46.py": "5cca0b907fab17228ad7f4ce55dde8d442c67f1ee31115b321c102ffd21e7573",
    "autopilot/cli46.py": "959d96c21ffdc8e7cf16f7abe9c7859a48c0e9aba8e3898893011d20c215aebc",
    "dot.py": "26330fd8afcb03fd2d0e7d270b5a24d569a99eb21bfa382b13b6689a2c74b5cd",
    "tests/test_cli46_integration.py": "173c944f8391d053057f93e62131116b03f4604a26cdae451e03acc8dcd872fa",
    "tests/test_cli46_unit.py": "65eb30db85aa72c874fd8287f7ce56a293b15e1339f05013fad2552944eaa647",
    "docs/autopilot/install.md": "c968cedd13b16b7f81986992b27086679297b7644089fcff6086721557517706",
    "docs/autopilot/README.md": "558887b06a70a8883c0b996196efeb9b2a08cd476449922095aca37deeab3e9a",
    "docs/hermes-tools/README.md": "7f4b0bd038ed77d722532f2f7b1784eae0a93913f859e6ebb190ae5a777dfe9b",
    "docs/integrations.md": "e21d8385cd68b5210c7e97847dd7f795248e076f5d5c5b9e5796be531d35361e",
    "docs/public-bridge/README.md": "f8c9f4a720b74193b027451b47a97c971c7019f44ed3daa4ee89173424f48745",
    "install46.sh": "4d9eb35ad1f1910557d8a7f029cc9cb4950a8ff82daf5abffd729cf3c23020a7",
    "README.md": "6bcfa504655dca1cf375b2c7c482de1d73ea0bda8d0264fa8e455275bd5b33c5",
    "tests/test_install46.py": "a2b4f44f187bedb15c16e36d7a33663767fd740d560bf55799124a287a5d2c08"
}
GUIDES = (
    "docs/autopilot/README.md", "docs/autopilot/install.md",
    "docs/public-bridge/README.md", "docs/hermes-tools/README.md"
)


class SnapshotContract(unittest.TestCase):
    def test_exact_author_bytes(self):
        self.assertEqual(len(PINS), 31)
        for name, digest in sorted(PINS.items()):
            with self.subTest(path=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), digest)

    def test_documented_files_and_local_references(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for guide in GUIDES:
            self.assertIn("(" + guide + ")", readme)
            page = ROOT / guide
            prose = page.read_text(encoding="utf-8")
            self.assertNotRegex(prose, r"[А-Яа-яЁё]")
            refs = re.findall(r"\]\(([^)]+)\)", prose)
            self.assertTrue(refs)
            for ref in refs:
                target = (page.parent / ref.split("#", 1)[0]).resolve()
                self.assertTrue(target.is_relative_to(ROOT))
                self.assertTrue(target.is_file(), ref)

    def test_explanations_state_limits_not_live_success(self):
        auto, install, public, hermes = [
            (ROOT / name).read_text(encoding="utf-8") for name in GUIDES]
        for verb in "start status inspect pause resume cancel history report".split():
            self.assertIn("dot-sandbox autopilot " + verb, auto)
        self.assertIn("does not start a live queue", auto)
        self.assertIn("checkout-bound", install)
        self.assertIn("uninstall", install)
        for guide in (public, hermes):
            self.assertIn("NOT_RUN", guide)
            self.assertIn("off by default", guide)
        self.assertIn("buffered SSE", public)
        self.assertIn("[DONE]", public)
        req, reply = [json.loads(v) for v in re.findall(r"```json\n(.*?)\n```", hermes, re.S)]
        call, = req["tool_calls"]
        self.assertEqual(reply["tool_call_id"], call["id"])
        self.assertEqual(reply["role"], "tool")
        ast.parse(re.search(r"```python\n(.*?)\n```", public, re.S)[1])

    def test_old_updater_is_not_an_autopilot_build(self):
        # Do not mistake a reproducible legacy ZIP for deployment of the new code.
        syntax = ast.parse((ROOT / "release_pack.py").read_text(encoding="utf-8"))
        assignment, = [node for node in syntax.body if isinstance(node, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "FILES" for t in node.targets)]
        package = set(ast.literal_eval(assignment.value.args[0].func.value).split())
        self.assertIn("dot.py", package)
        self.assertTrue({"autopilot/release.py", "autopilot/cli46.py",
                         "install46.sh", "bridge/_service.py"}.isdisjoint(package))


class LocalState(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).absolute()

    def register(self, project="demo"):
        reply = command("start", state_root=self.root, project=project,
                        goal="Correct the sum in sums.py. Keep the public function unchanged.")
        self.assertEqual(reply["state"], "CREATED")
        return reply["task_id"]

    def invoke(self, action, tid):
        return command(action, state_root=self.root, task_id=tid)

    def test_scoped_reopen_and_report_not_success(self):
        left = self.register("left")
        right = self.register("right")
        self.assertNotEqual(left, right)
        first = self.invoke("inspect", left)
        self.assertEqual(first["project"], "left")
        self.assertEqual(first["route"], "direct")
        self.assertGreater(first["limits"]["time_s"], 0)
        self.assertEqual(self.invoke("pause", left)["state"], "PAUSED")
        self.assertEqual(self.invoke("inspect", right)["state"], "CREATED")
        self.assertEqual(self.invoke("resume", left)["state"], "ANALYZING")
        self.assertEqual(self.invoke("report", left)["report"]["status"], "NOT_RUN")
        self.assertEqual({row["task_id"] for row in
                          command("status", state_root=self.root)["tasks"]}, {left, right})

    def test_cancelled_task_has_no_success_and_rejected_control_is_inert(self):
        tid = self.register()
        self.assertEqual(self.invoke("cancel", tid)["state"], "CANCELLED")
        before = self.invoke("history", tid)
        for action in ("resume", "pause", "cancel"):
            with self.subTest(action=action), self.assertRaises(ReleaseError) as err:
                self.invoke(action, tid)
            self.assertEqual(err.exception.code, "conflict")
        self.assertEqual(self.invoke("history", tid), before)
        self.assertEqual(self.invoke("report", tid)["report"]["status"], "NOT_RUN")
