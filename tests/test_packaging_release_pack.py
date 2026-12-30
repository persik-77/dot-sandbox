"""Independent Core-only delivery checks. No Git, key, worktree or install."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_pack as pack


# The v0.4.0 updater is a different product from the full source checkout.
CORE = set("""
    .dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
    dot dot-sandbox install.sh run.sh remote/connect.py
    profiles/manifest.json profiles/package.json examples/profile-smoke.py
    examples/demo/README.md examples/demo/sums.py examples/demo/test_sums.py
    examples/fullstack/api.py examples/fullstack/test_api.py
""".split())
CORE.update(name + ".py" for name in """
    build_env checkpoints cli compare connect_guide core dashboard dot
    environments handoff init_wizard integrations intelligence lifecycle policy
    projects results review sessions setup_cli smoke storage updater verify wire_meter
""".split())
CORE.update(f"examples/{project}/{asset}" for project in ("fullstack", "react")
            for asset in ("package.json", "index.html", "src/main.jsx"))


class CoreBoundary(unittest.TestCase):
    def setUp(self):
        self.rev = "b" * 40
        self.names = sorted(CORE)
        self.data = {name: b"# benign\n" for name in CORE}
        self.data["dot.py"] += f"# version='Dot Sandbox {pack.VERSION}'\n".encode()
        self.reads = []
        self.enterContext(patch.object(pack, "git", side_effect=self.git))

    def git(self, *args):
        if args == ("cat-file", "-t", self.rev):
            return b"commit\n"
        if args[:2] == ("cat-file", "blob"):
            self.assertIn(args[2], CORE)
            self.reads.append(args[2])
            return self.data[args[2]]
        self.assertEqual(args, ("ls-tree", "-rz", self.rev, "--", *sorted(CORE)))
        return b"".join(f"100644 blob {name}\t{name}\0".encode() for name in self.names)

    def rejected(self):
        out = MagicMock()
        with self.assertRaises(ValueError) as err:
            pack.build(self.rev, out)
        self.assertNotIn("synthetic", str(err.exception).lower())
        out.mkdir.assert_not_called()

    def test_exact_core_only_and_no_private_reads(self):
        self.assertEqual(len(CORE), 50)
        self.assertEqual(pack.FILES, CORE)
        self.data["NOTICE"] = b"export BOT_TOKEN=$SYNTHETIC_TOKEN\n"
        self.data["run.sh"] = b'export API_KEY="${SYNTHETIC_KEY}"\n'
        self.data["core.py"] = b"token = read_from_config()\n"
        with zipfile.ZipFile(io.BytesIO(pack.archive(self.rev))) as z:
            self.assertEqual(z.namelist(), sorted('cli040.py' if n == 'cli.py' else n for n in CORE))
            self.assertIsNone(z.testzip())
            for name in CORE:
                self.assertEqual(z.read('cli040.py' if name == 'cli.py' else name), self.data[name])
        self.assertCountEqual(self.reads, CORE)

    def test_unexpected_tree_entries_reject_before_loading_any_blob(self):
        for name in (".env", "private/synthetic.db", "profiles/.env.local",
                     "install-autopilot.sh", "autopilot/release.py", "bridge/_service.py",
                     "examples/demo/../synthetic.key", "dot.py/synthetic"):
            with self.subTest(path=name):
                self.names = sorted(CORE | {name})
                self.rejected()
                self.assertEqual(self.reads, [])

    def test_quoted_secret_with_punctuation_in_allowlisted_content(self):
        for name, line in (
            ("core.py", b'BOT_TOKEN = "synthetic:dummy_marker"\n'),
            ("profiles/package.json", b'{"api-key":"synthetic!dummy_value"}\n'),
            ("run.sh", b"PASSWORD='synthetic%value.with.punctuation'\n"),
        ):
            with self.subTest(path=name), patch.dict(self.data, {name: line}):
                self.rejected()

    def test_unquoted_assignments_in_allowlisted_content(self):
        for name, line in (
            ("run.sh", b"export ACCESS_TOKEN=synthetic_dummy_value\n"),
            ("Dockerfile", b"ENV BOT_TOKEN=synthetic:dummy_value\n"),
            ("NOTICE", b"client_secret: synthetic_dummy_value\n"),
        ):
            with self.subTest(path=name), patch.dict(self.data, {name: line}):
                self.rejected()


if __name__ == "__main__":
    unittest.main()
