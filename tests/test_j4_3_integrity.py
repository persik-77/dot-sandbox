"""Guard the original review controls; do not approve candidate product bytes.

The anchor covers all 110 input tests/ files and the three example tests.
Additive regression files need not rewrite it. This is independent of, and
must run alongside, review46_6_snapshot and review46_2_cycle.
"""
import ast
from hashlib import sha256
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    ROOT = Path(sys.argv[2]).resolve(strict=True)
    del sys.argv[1:3]

# Sorted path-relative SHA256SUMS, two spaces, LF, final newline.
ORIGINAL_TESTS = """
examples/demo/test_sums.py examples/fullstack/test_api.py examples/python-bot/test_bot.py
tests/connect_integration.py tests/integration.py tests/project_integration.py
tests/review46_1_core_cli.py tests/review46_1_optional_boundary.py tests/review46_2_cycle.py
tests/review46_2_linux.py tests/review46_2_receipts.py tests/review46_3_candidate.py
tests/review46_3_personal.py tests/review46_3_public.py tests/review46_4_contract.py
tests/review46_4_documented_round.py tests/review46_4_evidence.py tests/review46_5_faults.py
tests/review46_5_queue.py tests/review46_5_r2_recovery.py tests/review46_6_evidence.py
tests/review46_6_packer.py tests/review46_6_snapshot.py tests/review_integration.py
tests/run_g4_5_excluded.py tests/test_040.py tests/test_040_cli.py tests/test_040_env.py
tests/test_040_integration.py tests/test_040_lifecycle.py tests/test_040_profiles.py
tests/test_040_security.py tests/test_040_tui.py tests/test_040_updates.py
tests/test_040_verify.py tests/test_a027.py tests/test_a028.py tests/test_a029.py
tests/test_a030.py tests/test_a031.py tests/test_a032.py tests/test_a033.py tests/test_a034.py
tests/test_a035.py tests/test_a036.py tests/test_a037.py tests/test_a038.py tests/test_a039.py
tests/test_a040.py tests/test_a041.py tests/test_a042.py tests/test_a048.py tests/test_a049.py
tests/test_a050.py tests/test_a051.py tests/test_a052.py tests/test_ap009.py tests/test_ap010.py
tests/test_ap011.py tests/test_ap012.py tests/test_ap013.py tests/test_ap014.py
tests/test_ap015.py tests/test_ap016.py tests/test_ap017.py tests/test_ap018.py
tests/test_ap019.py tests/test_ap020.py tests/test_ap021.py tests/test_ap022.py
tests/test_ap023.py tests/test_ap024.py tests/test_ap025.py tests/test_ap026.py
tests/test_bridge46.py tests/test_bridge46_install.py tests/test_bridge_http.py
tests/test_cli46_integration.py tests/test_cli46_unit.py tests/test_engine_joint.py
tests/test_g3_1_cycle.py tests/test_g3_2_runtime.py tests/test_g3_3_personal_bridge.py
tests/test_g3_4_cli_bridge.py tests/test_g3_5_verify46.py tests/test_g3_6_chain.py
tests/test_g4_2_install.py tests/test_g4_3_upgrade.py tests/test_g4_4_release.py
tests/test_g4_5_isolated.py tests/test_g4_6_delivery.py tests/test_g9_1_protocol.py
tests/test_g9_2_bridge_deadlines.py tests/test_g9_3_public_package.py
tests/test_g9_4_hermes_rounds.py tests/test_g9_5_public_client.py
tests/test_g9_6_hermes_bridge.py tests/test_hermes_tools.py tests/test_install46.py
tests/test_personal_bridge.py tests/test_r2_1_release.py tests/test_r2_2_bridge.py
tests/test_r2_3_runtime.py tests/test_r2_4_verify46.py tests/test_r2_5_cli46.py
tests/test_r2_6_docs.py tests/test_r2_6_install.py tests/test_release46_composition.py
tests/test_release_pack.py tests/test_resume15a_6.py tests/test_resume15a_runtime.py
tests/test_runtime46.py tests/test_verify46.py
""".split()
ANCHOR = "843e570022acf144836e6278594844ed633fb1f1756a2cc07e517ff83913f556"


def read(name):
    path = ROOT / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"indirect or missing source: {name}")
    return path.read_bytes()


def fingerprint(names, reader):
    digest = sha256()
    for name in sorted(names):
        digest.update(f"{sha256(reader(name)).hexdigest()}  {name}\n".encode())
    return digest.hexdigest()


def literal(name, target):
    value, = (node.value for node in ast.parse(read(name)).body
              if isinstance(node, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == target for t in node.targets))
    return ast.literal_eval(value)


class HistoricalControls(unittest.TestCase):
    def test_existing_checks_are_byte_exact(self):
        self.assertEqual(len(set(ORIGINAL_TESTS)), 113)
        self.assertEqual(fingerprint(ORIGINAL_TESTS, read), ANCHOR,
                         "existing test bytes changed; do not re-pin to the candidate")

    def test_review_anchors_are_still_linked(self):
        pins = literal("tests/review46_6_snapshot.py", "PINS")
        self.assertEqual(len(pins), 31)
        self.assertEqual(literal("tests/review46_2_cycle.py", "PIN"), pins["install46.sh"])
        for name, digest in pins.items():
            with self.subTest(path=name):
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                self.assertTrue(read(name), "referenced product member missing or empty")
        # No assertion that new bytes equal the old pins here: that decision
        # belongs exclusively to the original, unchanged review tests.

    def test_fingerprint_detects_repin_deletion_rename_and_final_newline(self):
        source = {"a": b"old\n", "b": b"stable"}
        anchor = fingerprint(source, source.__getitem__)
        for changed in (dict(source, a=b"new\n"), {"a": source["a"]},
                        {"c": source["a"], "b": source["b"]}, dict(source, a=b"old")):
            with self.subTest(keys=tuple(changed)):
                self.assertNotEqual(fingerprint(changed, changed.__getitem__), anchor)


if __name__ == "__main__":
    unittest.main()
