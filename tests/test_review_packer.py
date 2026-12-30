"""A100: exercise the candidate's unsigned packer in an isolated copy only.

The packer is real Python code. Git objects and the output sink are in-memory
fixtures. Nothing is signed, installed, published, or executed from a ZIP.
This is NOT a native build, Git integration or evidence of live acceptance.
"""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile


class Output:
    """Small write-only sink: never materialize an installable package."""
    def __init__(self):
        self.payload = {}
        self.mode = None

    def mkdir(self, *, mode):
        if self.mode is not None:
            raise FileExistsError
        self.mode = mode

    def __truediv__(self, filename):
        class Member:
            def write_bytes(_, content):
                if filename in self.payload:
                    raise AssertionError("output overwritten")
                self.payload[filename] = content
                return len(content)
        return Member()


class PackerContract(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "release_pack.py"
        spec = importlib.util.spec_from_file_location("candidate_packer", path)
        self.pack = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pack)
        self.commit = "d" * 40
        self.names = sorted(self.pack.FILES)
        self.assertTrue({"dot", "dot.py", "dot-sandbox", "install.sh",
                         "run.sh", "LICENSE", "NOTICE", "core.py"} <= set(self.names))
        self.objects = {name: b"# benign fixture\n" for name in self.names}
        self.objects["dot.py"] += f"# version='Dot Sandbox {self.pack.VERSION}'\n".encode()
        self.modes = {n: ("100755" if n in {"dot", "dot-sandbox", "run.sh"}
                          else "100644") for n in self.names}
        self.order = list(self.names)
        self.queried = []
        guard = patch.object(self.pack, "git", side_effect=self.git)
        guard.start()
        self.addCleanup(guard.stop)

    def git(self, *args):
        if args == ("cat-file", "-t", self.commit):
            return b"commit\n"
        if args[:2] == ("cat-file", "blob"):
            self.assertEqual(len(args), 3)
            self.queried.append(args[2])
            return self.objects[args[2]]
        self.assertEqual(args, ("ls-tree", "-rz", self.commit, "--", *self.names))
        return b"".join(f"{self.modes[n]} blob {n}\t{n}\0".encode() for n in self.order)

    def build(self):
        out = Output()
        self.pack.build(self.commit, out)
        self.assertEqual(out.mode, 0o700)
        self.assertEqual(sorted(out.payload), [
            "dot-sandbox-linux-amd64.zip", "dot-sandbox-linux-arm64.zip", "manifest.json"])
        return out.payload

    def test_exact_manifest_data_fixed_headers_and_order(self):
        first = self.build()
        self.assertCountEqual(self.queried, self.names)
        self.order.reverse()
        self.assertEqual(first, self.build())
        expected_hashes = {}
        for arch in ("amd64", "arm64"):
            data = first[f"dot-sandbox-linux-{arch}.zip"]
            expected_hashes[arch] = hashlib.sha256(data).hexdigest()
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                self.assertEqual(z.namelist(), ['cli040.py' if n == 'cli.py' else n for n in self.names])
                self.assertIsNone(z.testzip())
                for item in z.infolist():
                    source = 'cli.py' if item.filename == 'cli040.py' else item.filename
                    self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                    self.assertEqual(item.create_system, 3)
                    self.assertEqual(item.compress_type, zipfile.ZIP_STORED)
                    self.assertEqual(item.external_attr >> 16, int(self.modes[source], 8))
                    self.assertEqual(z.read(item), self.objects[source])
        self.assertEqual(len(set(expected_hashes.values())), 1)
        expected = dict(version=self.pack.VERSION, settings_schema=1,
                        revision=self.commit, sha256=expected_hashes)
        self.assertEqual(first["manifest.json"], (json.dumps(expected, sort_keys=True) + "\n").encode())

    def test_input_change_invalidates_hash_and_restoring_bytes_reproduces_it(self):
        before = self.build()
        original = self.objects["NOTICE"]
        self.objects["NOTICE"] = b"updated fixture\n"
        after = self.build()
        for name in before:
            self.assertNotEqual(before[name], after[name], name)
        self.objects["NOTICE"] = original
        self.assertEqual(before, self.build())

    def test_mode_change_is_observable(self):
        before = self.build()
        self.modes["NOTICE"] = "100755"
        self.assertNotEqual(self.build()["manifest.json"], before["manifest.json"])

    def test_commit_metadata_is_bound_even_when_blobs_match(self):
        before = self.build()
        self.commit = "e" * 40
        after = self.build()
        self.assertEqual(before["dot-sandbox-linux-amd64.zip"],
                         after["dot-sandbox-linux-amd64.zip"])
        self.assertNotEqual(before["manifest.json"], after["manifest.json"])
        self.assertEqual(json.loads(after["manifest.json"])["revision"], self.commit)

    def test_duplicate_tree_entry_does_not_issue_outputs(self):
        self.order.append("NOTICE")
        target = Output()
        with self.assertRaises(ValueError):
            self.pack.build(self.commit, target)
        self.assertEqual(target.payload, {})
        self.assertIsNone(target.mode)

    def test_limit_counts_final_zip_directory_and_accepts_exact_size(self):
        size = len(self.pack.archive(self.commit))
        with patch.object(self.pack, "LIMIT", size):
            self.assertEqual(len(self.pack.archive(self.commit)), size)
        target = Output()
        with patch.object(self.pack, "LIMIT", size - 1), self.assertRaises(ValueError):
            self.pack.build(self.commit, target)
        self.assertEqual(target.payload, {})
        self.assertIsNone(target.mode)


if __name__ == "__main__":
    unittest.main()
