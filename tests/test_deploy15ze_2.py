"""Independent offline release-boundary checks. No signatures, keys or transport."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import environments
import release_pack
import updater

SOURCE_ASSETS = {
    "dot", "dot-sandbox", "run.sh", "remote/connect.py", "examples/demo/sums.py",
    "examples/demo/test_sums.py", "examples/demo/README.md",
}


def source_names():
    # Independently enumerate the legacy source-style archive. Unknown new
    # top-level modules must still break the exact-membership assertion.
    return set(environments.FILES) | SOURCE_ASSETS | ({p.name for p in ROOT.glob("*.py")} - SOURCE_ONLY)


SOURCE_ONLY = {'setup071.py', 'setup071_common.py', 'security071.py', 'security071_mcp.py'}


def archive(names, extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as out:
        for name in sorted(names):
            out.write(ROOT / name, name)
        if extra is not None:
            out.writestr(extra, b"# inert, not part of this release\n")
    return stream.getvalue()


class OfflineUpdate(unittest.TestCase):
    def setUp(self):
        for module in (environments, release_pack, updater):
            self.assertEqual(Path(module.__file__).resolve().parent, ROOT)
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_source_roundtrip_members(self):
        """Pass the actual source archive through extract before inspecting its contents."""
        dest = self.root / "source"
        dest.mkdir()
        names = source_names()
        try:
            updater.extract(archive(names), dest)
        except ValueError as exc:
            self.fail(f"{exc}; extra={sorted(names - updater.core_files() - {'release_pack.py'})!r}")
        self.assertEqual(names, updater.core_files() | {"release_pack.py"})
        self.assertEqual(len(names), 50)
        self.assertEqual(updater.validate_tree(dest), updater.validate_tree(ROOT))
        self.assertEqual({str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()}, names)

    def test_core_boundary(self):
        self.assertEqual(len(updater.core_files()), 49)
        self.assertEqual(release_pack.FILES, updater.core_files() | {"install.sh"})
        self.assertNotIn("verify_repair15z_1.py", release_pack.FILES)

    def test_reject_foreign_files_before_extraction(self):
        for name in ("extra.py", "notes.txt", "verify_repair15z_1.py", *SOURCE_ONLY):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "^Unexpected release entry$"):
                    updater.extract(archive(release_pack.FILES, name), self.root)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_incomplete_core(self):
        updater.extract(archive(release_pack.FILES - {"verify.py"}), self.root)
        with self.assertRaisesRegex(ValueError, "^Incomplete installation: verify[.]py$"):
            updater.validate_tree(self.root)

    def test_clean_staging_and_rollback(self):
        # Starting at the extraction boundary. This does not claim verification
        # of signatures or of the update --apply CLI.
        home = self.root / "home"
        env = {"HOME": str(self.root), "DOT_HOME": str(home)}
        with patch.dict(os.environ, env):
            versions = updater.private(updater.state_root() / "versions")
            self.assertFalse((versions / "active.json").exists())
            self.assertEqual(updater.selected(versions), {"current": str(ROOT), "previous": None})
            stage = versions / "fresh"
            stage.mkdir(mode=0o700)
            updater.extract(archive(release_pack.FILES), stage)
            self.assertEqual({str(p.relative_to(stage)) for p in stage.rglob("*") if p.is_file()},
                             release_pack.FILES)
            for name in release_pack.FILES:
                self.assertEqual((stage / name).read_bytes(), (ROOT / name).read_bytes(), name)
            digest = updater.validate_tree(stage)
            old_digest = updater.validate_tree(ROOT)
            self.assertEqual(digest, old_digest)
            updater.activate(versions, str(stage), str(ROOT),
                             hashes={"current": digest, "previous": old_digest})
            choice = updater.selected(versions)
            self.assertEqual(updater.checked(choice, "current"), stage)
            self.assertEqual(updater.checked(choice, "previous"), ROOT)
            def cli(*args):
                return subprocess.run([sys.executable, "-IBS", str(ROOT / "updater.py"), *args],
                                      cwd=self.root, env=env, text=True, capture_output=True,
                                      timeout=20)
            show = cli("--version")
            self.assertEqual(show.returncode, 0, show.stderr)
            self.assertEqual(show.stdout.strip(), "Dot Sandbox 0.7.4")
            profiles = cli("env", "list")
            self.assertEqual(profiles.returncode, 0, profiles.stderr)
            self.assertTrue(json.loads(profiles.stdout))
            preview = cli("rollback")
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertEqual(updater.selected(versions), choice)
            rolled = cli("rollback", "--apply")
            self.assertEqual(rolled.returncode, 0, rolled.stderr)
            restored = updater.selected(versions)
            self.assertEqual(updater.checked(restored, "current"), ROOT)
            self.assertEqual(updater.checked(restored, "previous"), stage)
            selector = versions / "active.json"
            original = selector.read_bytes()
            (stage / "verify.py").write_text("# damaged fixture\n")
            rejected = cli("rollback", "--apply")
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            self.assertIn("Installation has changed", rejected.stderr)
            self.assertEqual(selector.read_bytes(), original)
            self.assertEqual(updater.checked(updater.selected(versions), "current"), ROOT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
