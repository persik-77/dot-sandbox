"""Eco16 admission and copy boundaries. No installer, keys, shell or real child."""
import ast
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "qa-kit/qa/eco16_release/lifecycle_copy.py"
gate = SimpleNamespace(**runpy.run_path(str(GATE), run_name="_test_eco16_copy"))


def digest(data):
    return sha256(data).hexdigest()


def trusted(relative, expected):
    path = ROOT / relative
    if digest(path.read_bytes()) != expected:
        raise ValueError("unexpected QA dependency")
    return gate.library(path)


qa = trusted("qa-kit/qa/finish15nextzf/lifecycle.py", gate.KIT)
v = trusted("tools/validate_deploy15ze.py", gate.VALIDATOR)
BASIC = ["--checkout", "/frozen", "--manifest", "/review/list", "--sha256", "a" * 64]
ALLOW = ["--operator-approved", "--new-work", "/private/fresh"]


class Admission(unittest.TestCase):
    def test_pins_are_distinct_and_not_replaced(self):
        rc_path = ROOT / "qa-kit/qa/finish15nextzf/rc-lifecycle.py"
        self.assertFalse((ROOT / "rc-lifecycle.py").exists())
        self.assertEqual(digest(rc_path.read_bytes()),
                         "5f7449a5ac6b035f3c75a035cbd1fa149cd25edf52f9c1a123fd1ad80768fbc8")
        rc, = [ast.literal_eval(node.value) for node in ast.parse(rc_path.read_bytes()).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "PIN"]
        self.assertEqual(len({qa.PIN, gate.BASE, rc}), 3)
        self.assertEqual(qa.PIN, "dd513730de047e4e022e5bc4bf83afa7ff5215adf12521764c3b7e0d84127493")

    def test_approval_and_previous_inputs_are_gate_specific(self):
        self.assertEqual(gate.parse(["preflight", *BASIC]).gate, "preflight")
        self.assertTrue(gate.parse(["clean", *BASIC, *ALLOW]).operator_approved)
        for args in (["preflight", *BASIC, *ALLOW], ["clean", *BASIC],
                     ["switch", *BASIC, *ALLOW], ["core", *BASIC, *ALLOW, "--previous", "/old",
                      "--previous-manifest", "/m", "--previous-pin", "b" * 64],
                     ["clean", *BASIC, "--operator-app", "--new-work", "/private/fresh"]):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                gate.parse(args)

    def test_repeated_or_indirect_arguments_rejected(self):
        with self.assertRaises(gate.Blocked):
            gate.parse(["preflight", *BASIC, "--sha256=other"])
        for name in ("relative", "/root/../escape", "/a//b", "//ambiguous", "/a/./b"):
            with self.subTest(name=name), self.assertRaises(gate.Blocked):
                gate.absolute(name)

    def test_canonical_manifest_and_independent_digest_required(self):
        raw = v.encode({"a": "0" * 64})
        with self.assertRaises(ValueError):
            v.parse(raw, "0" * 64)
        for malformed in (raw * 2, raw[:-1], raw.replace(b"  a", b"  ../a"),
                          raw.replace(b"  a", b"  a.pyc"), raw.replace(b"  a", b"  .git/a")):
            with self.subTest(raw=malformed), self.assertRaises(ValueError):
                v.parse(malformed, digest(malformed))

    def test_offline_scope_and_kit_count_are_fixed(self):
        members = qa.core_names(ROOT)
        rows = {name: digest((ROOT / name).read_bytes()) for name in members}
        proof = gate.expected_offline(qa, ROOT, rows)
        self.assertEqual((len(members), proof["passed"], proof["launcher_required"]), (50, 18, 31))
        for key in ("clean_install", "signed_update", "real_rollback"):
            self.assertEqual(proof[key], "NOT_RUN")
        altered = SimpleNamespace(Stop=qa.Stop, parse_json=qa.parse_json,
                                  preflight=lambda *_: print(json.dumps(proof | {"passed": 17})))
        with self.assertRaises(gate.Blocked):
            gate.preflight(altered, ROOT, rows, proof)

    def test_copied_preflight_requires_exact_child_evidence(self):
        args = gate.parse(["clean", *BASIC, *ALLOW])
        expected = {"gate": "preflight", "gate_status": "PASS", "candidate": args.sha256,
                    "release_authorized": False, "review46": {"bytes": "BLOCKED"}}
        good = json.dumps(expected).encode()
        with patch.object(subprocess, "run") as child:
            child.return_value = SimpleNamespace(returncode=0, stdout=good, stderr=b"")
            gate.child_preflight(qa, Path("/copy"), args, expected)
            command, = child.call_args.args
            self.assertIn("/copy", command)
            self.assertNotIn("/frozen", command)
            self.assertNotIn("--operator-approved", command)
            for code, output, err in ((1, good, b""), (0, good, b"warning"),
                                      (0, good + good, b""), (0, b"{}", b""),
                                      (0, good.replace(b"false", b"0"), b""),
                                      (0, good.replace(b"BLOCKED", b"MATCH"), b""),
                                      (0, good.replace(b"a" * 64, b"b" * 64), b"")):
                child.return_value = SimpleNamespace(returncode=code, stdout=output, stderr=err)
                with self.subTest(output=output), self.assertRaises((ValueError, qa.Stop)):
                    gate.child_preflight(qa, Path("/copy"), args, expected)

    def test_import_shadow_rejected_before_candidate_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "tests").mkdir()
            for name in gate.origins(ROOT):
                folder = root / "tests" if name.startswith("test_") else root
                (folder / (name + ".py")).write_text("raise AssertionError()")
            self.assertEqual(len(gate.origins(root)), 6)
            (root / "test_g4_3_upgrade.py").write_text("raise AssertionError()")
            gate.PathFinder.invalidate_caches()
            with self.assertRaises(gate.Blocked):
                gate.origins(root)

    def test_doc_only_change_is_not_switch_or_core_update(self):
        rows = {p.relative_to(ROOT).as_posix(): "a" * 64
                for p in (ROOT / "autopilot").rglob("*.py")}
        rows.update({n: "a" * 64 for n in qa.core_names(ROOT) | {"install46.sh", "README.md"}})
        for mode in ("core", "switch"):
            with self.subTest(mode=mode), self.assertRaises(gate.Blocked):
                gate.distinct(qa, ROOT, rows, rows | {"README.md": "b" * 64}, mode)
            gate.distinct(qa, ROOT, rows, rows | {"policy.py": "b" * 64}, mode)
        with self.assertRaises(gate.Blocked):
            gate.distinct(qa, ROOT, rows, rows | {"install.sh": "b" * 64}, "core")


class CopyBoundary(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.base / "source"
        self.source.mkdir()
        (self.source / "sub").mkdir()
        self.rows = {}
        for name in ("a", "sub/b"):
            data = name.encode()
            (self.source / name).write_bytes(data)
            self.rows[name] = digest(data)
        self.manifest = self.base / "manifest"
        raw = v.encode(self.rows)
        self.manifest.write_bytes(raw)
        self.pin = digest(raw)

    def test_nonempty_previous_is_not_a_valid_eco16_floor(self):
        data = (v, qa, self.source, self.manifest, self.pin)
        self.assertEqual(gate.snapshot(*data)[0], self.rows)
        with self.assertRaises(gate.Blocked):
            gate.snapshot(*data, self.rows)
        substituted = {f"x{i}": "0" * 64 for i in range(368)}
        with self.assertRaises(gate.Blocked):
            gate.snapshot(*data, substituted)

    def test_copy_does_not_alias_original_and_cannot_be_reused(self):
        target = self.base / "copy"
        gate.stage(v, self.source, self.rows, target)
        self.assertFalse((target / "a").samefile(self.source / "a"))
        (target / "a").write_bytes(b"edited")
        gate.tree(v, self.source, self.rows)
        with self.assertRaises(gate.Blocked):
            gate.tree(v, target, self.rows)
        with self.assertRaises(FileExistsError):
            gate.stage(v, self.source, self.rows, target)

    def test_empty_extra_directory_is_drift(self):
        (self.source / "unlisted").mkdir()
        with self.assertRaises(gate.Blocked):
            gate.tree(v, self.source, self.rows)

    def test_hardlinked_file_blocked(self):
        os.link(self.source / "a", self.base / "alias")
        with self.assertRaises(ValueError):
            gate.tree(v, self.source, self.rows)

    def test_symlink_and_nested_layout_blocked(self):
        alias = self.base / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        for paths in ((alias, self.manifest), (self.source, self.source / "sub")):
            with self.subTest(paths=paths), self.assertRaises(gate.Blocked):
                gate.separate(*paths)

    def test_in_place_replacement_detected_even_on_failure(self):
        replacement = self.base / "other"
        replacement.write_bytes(b"a")
        with self.assertRaisesRegex(gate.Blocked, "drift"):
            with gate.unchanged(lambda: gate.tree(v, self.source, self.rows), "drift"):
                replacement.replace(self.source / "a")
                raise RuntimeError("interrupted")

    def test_private_fresh_scratch_and_no_input_overlap(self):
        parent = self.base / "work"
        parent.mkdir(mode=0o700)
        work = parent / "run"
        inputs = [self.source, self.manifest]
        with self.assertRaises(gate.Blocked):
            gate.new_work(self.source / "unsafe", inputs, os.getuid())
        gate.new_work(work, inputs, os.getuid())
        self.assertEqual(work.stat().st_mode & 0o777, 0o700)
        with self.assertRaises(gate.Blocked):
            gate.new_work(work, inputs, os.getuid())

    def test_restored_pointer_and_retained_bytes_both_matter(self):
        versions = self.base / "managed/core/versions"
        stage = versions / "new"
        prior = self.base / "prior"
        prior.mkdir()
        members = qa.core_names(ROOT)
        rows = {name: digest(b"synthetic") for name in members}
        old = rows | {"core.py": digest(b"older")}
        for name in members:
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"synthetic")
        pointer = versions / "active.json"
        current = qa.core_digest(old, members)
        previous = qa.core_digest(rows, members)
        selection = dict(current=str(prior), previous=str(stage),
                         hashes=dict(current=current, previous=previous))
        check = (qa, v, ROOT, rows, prior, old, self.base)
        pointer.write_text(json.dumps(selection | {"hashes": dict(current=previous, previous=current)}))
        with self.assertRaises(qa.Stop):
            gate.confirm_rollback(*check)
        pointer.write_text(json.dumps(selection))
        gate.confirm_rollback(*check)
        (stage / "core.py").write_bytes(b"tampered")
        with self.assertRaises(gate.Blocked):
            gate.confirm_rollback(*check)


if __name__ == "__main__":
    unittest.main()
