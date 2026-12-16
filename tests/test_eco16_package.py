"""Synthetic, offline contract tests; no Git, extraction, signing or installation."""
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import check_eco16_package as gate
import release_pack


REV = "a" * 40
AMD = "dot-sandbox-linux-amd64.zip"
ARM = "dot-sandbox-linux-arm64.zip"
META = "manifest.json"


def sha(data):
    return sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True) + "\n").encode()


def inputs(blobs):
    return b"".join(f"{sha(data)}  {name}\n".encode() for name, data in sorted(blobs.items()))


def sums(payload):
    return b"".join(f"{sha(payload[n])}  {n}\n".encode() for n in (META, AMD, ARM))


def bundle(raw, other=None):
    other = raw if other is None else other
    manifest = {"settings_schema": 1, "version": "0.4.0", "revision": REV,
                "sha256": {"amd64": sha(raw), "arm64": sha(other)}}
    return {META: encode(manifest), AMD: raw, ARM: other}


class Sink:
    def __init__(self):
        self.items = {}

    def mkdir(self, *, mode):
        self.mode = mode

    def __truediv__(self, name):
        class Member:
            def write_bytes(_, data):
                if name in self.items:
                    raise AssertionError("duplicate output")
                self.items[name] = data
                return len(data)
        return Member()


class Package(unittest.TestCase):
    def setUp(self):
        self.files = {name: b"# benign\n" for name in gate.CORE}
        self.files["dot.py"] += b"# Dot Sandbox 0.4.0\n"
        self.ref = self.files | {"release_pack.py": b"# in source only\n"}
        self.raw = inputs(self.ref)
        self.modes = {n: ("100755" if n in {"dot", "dot-sandbox", "run.sh"} else "100644")
                      for n in self.files}
        self.options = dict(revision=REV, input_pin=sha(self.raw),
                            mode_pin=sha(self.mode_bytes(self.modes)))
        self.zip = self.fixture()
        self.assets = bundle(self.zip)

    @staticmethod
    def mode_bytes(modes):
        return "".join(f"{modes[n]}  {n}\n" for n in sorted(modes)).encode()

    def fixture(self, *, replace=None, modes=None, names=None):
        data = self.files | (replace or {})
        modes = self.modes | (modes or {})
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for name in (sorted(data) if names is None else names):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = int(modes.get(name, "100644"), 8) << 16
                archive.writestr(info, data[name])
        return buf.getvalue()

    def check(self, payload=None, raw=None, **options):
        return gate.check(self.assets if payload is None else payload,
                          self.raw if raw is None else raw, **(self.options | options))

    def reject(self, reason, *args, **kwargs):
        with self.assertRaisesRegex(gate.Refused, "^(?:" + reason + ")$"):
            self.check(*args, **kwargs)

    def test_candidate_build_to_memory_against_independent_policy(self):
        self.assertEqual(len(set(gate.CORE)), 50)
        self.assertEqual(release_pack.FILES, set(gate.CORE))

        def git(*args):
            if args == ("cat-file", "-t", REV):
                return b"commit\n"
            if args[:2] == ("cat-file", "blob"):
                return self.files[args[2]]
            self.assertEqual(args, ("ls-tree", "-rz", REV, "--", *sorted(self.files)))
            return b"".join(f"{self.modes[n]} blob {n}\t{n}\0".encode()
                            for n in reversed(sorted(self.files)))

        out = Sink()
        with patch.object(release_pack, "git", git):
            release_pack.build(REV, out)
        self.assertEqual(out.mode, 0o700)
        self.assertEqual(out.items, self.assets)
        result = self.check(out.items)
        self.assertEqual(result["artifact"], "MATCH_UNSIGNED_ONLY")
        self.assertEqual(result["live_acceptance"], "NOT_RUN")
        self.assertEqual(result["source_glob"], "MATCH_LIST_ONLY")
        self.assertEqual(result["source_members"], 50)
        self.assertEqual(result["selector_members"], 49)
        expected = {n: sha(b) for n, b in self.files.items() if n != "install.sh"}
        self.assertEqual(result["selector_sha256"], sha(json.dumps(expected, sort_keys=True).encode()))

    def test_current_source_conflict_not_masked_by_matching_unsigned_assets(self):
        raw = inputs(self.ref | {"rc-lifecycle.py": b"# QA\n",
                                 "qa-kit/qa/finish15nextzf/lifecycle.py": b"# QA\n"})
        result = self.check(raw=raw, input_pin=sha(raw))
        self.assertEqual(result["artifact"], "MATCH_UNSIGNED_ONLY")
        self.assertEqual(result["source_glob"], "BLOCKED")
        self.assertEqual(result["source_members"], 51)
        self.assertIs(result["rc_lifecycle_extra"], True)
        self.assertEqual(result["extra_root_python"], 1)

    def test_glob_also_catches_directories_ending_in_py(self):
        raw = inputs(self.ref | {"other.py/child": b"data"})
        result = self.check(raw=raw, input_pin=sha(raw))
        self.assertEqual(result["source_glob"], "BLOCKED")
        self.assertEqual(result["source_members"], 51)
        self.assertIs(result["rc_lifecycle_extra"], False)

    def test_ci_layout_and_checksum_coverage_are_exact(self):
        ci = self.assets | {"SHA256SUMS": sums(self.assets)}
        self.assertEqual(self.check(ci, ci=True)["layout"], "ci")
        self.reject("ASSET_SET", ci)
        self.reject("ASSET_SET", ci=True)
        for bad in (b"stale\n", sums(self.assets) * 2, sums(self.assets).split(b"\n", 1)[1]):
            self.reject("CI_SUMS", ci | {"SHA256SUMS": bad}, ci=True)

    def test_no_stale_signature_unknown_output_or_missing_arch(self):
        for name in ("manifest.sig", ".extra", "package.zip"):
            self.reject("ASSET_SET", self.assets | {name: b"x"})
        self.reject("ASSET_SET", {AMD: self.zip, META: self.assets[META]})

    def test_arches_must_be_identical_even_with_individually_correct_digests(self):
        self.reject("ARCH_PAIR", bundle(self.zip, self.fixture(replace={"NOTICE": b"other"})))

    def test_input_pin_prevents_replacing_source_along_with_assets(self):
        raw = inputs(self.ref | {"NOTICE": b"changed"})
        self.reject("INPUT_PIN", bundle(self.fixture(replace={"NOTICE": b"changed"})), raw)

    def test_ambiguous_inventory_records_are_rejected_even_with_matching_pin(self):
        first = self.raw.splitlines(keepends=True)[0]
        self.reject("INPUT_PATH", raw=self.raw + first, input_pin=sha(self.raw + first))
        for name in ("../x", "a//b", "/x", "./x", "x/../y", "dot.py/nested"):
            raw = self.raw + inputs({name: b"bad"})
            self.reject("INPUT_PATH", raw=raw, input_pin=sha(raw))
        for raw in (self.raw[:-1], self.raw + b"\n", self.raw.replace(b"  ", b"\t", 1)):
            self.reject("INPUT_PIN|INPUT_RECORD", raw=raw, input_pin=sha(raw))
        for name in ("dot", "install.sh", "release_pack.py"):
            raw = inputs({n: b for n, b in self.ref.items() if n != name})
            self.reject("INPUT_INCOMPLETE", raw=raw, input_pin=sha(raw))

    def test_rehashed_payload_is_not_an_authority_even_for_install_wrapper(self):
        for name in ("install.sh", "dot.py", "NOTICE", "examples/demo/sums.py"):
            damaged = bundle(self.fixture(replace={name: b"edited"}))
            damaged["SHA256SUMS"] = sums(damaged)
            self.reject("MEMBER_SHA", damaged, ci=True)

    def test_wrong_version_revision_types_and_duplicate_keys(self):
        m = json.loads(self.assets[META])
        for changes in ({"version": "0.4.1"}, {"revision": "b" * 40},
                        {"settings_schema": True}, {"settings_schema": 1.0}, {"x": 1},
                        {"sha256": {"arm64": sha(self.zip)}}):
            self.reject("MANIFEST", self.assets | {META: encode(m | changes)})
        for bad in (b'{"version":"0.4.0",' + self.assets[META][1:],
                    self.assets[META].replace(b'"amd64":', b'"amd64":"x","amd64":'),
                    self.assets[META].rstrip()):
            self.reject("MANIFEST", self.assets | {META: bad})
        self.reject("REVISION", revision="HEAD")

    def test_reordered_missing_foreign_or_traversal_member(self):
        names = sorted(self.files)
        self.reject("ZIP_LOCAL", bundle(self.fixture(names=names[::-1])))
        self.reject("ZIP_LOCAL", bundle(self.fixture(names=names[1:])))
        for name in ("../file", "rc-lifecycle.py", "autopilot/release.py",
                     "release_pack.py", "bridge/__init__.py", "qa/a", "watcher/tool.py"):
            self.reject("ZIP_LOCAL", bundle(self.fixture(replace={name: b"inert"})))

    def test_duplicate_member_does_not_replace_a_required_one(self):
        # Replace one same-length filename in both headers, leaving valid offsets.
        raw = self.zip.replace(b"policy.py", b"review.py")
        self.assertNotEqual(raw, self.zip)
        self.reject("ZIP_LOCAL", bundle(raw))

    def test_mode_change_is_pinned_not_just_observed(self):
        self.reject("MODE_PIN", bundle(self.fixture(modes={"NOTICE": "100755"})))
        self.reject("MODE_PIN", mode_pin=None)
        for mode in ("120777", "040755", "100777"):
            altered = self.modes | {"NOTICE": mode}
            self.reject("ZIP_MODE", bundle(self.fixture(modes=altered)),
                        mode_pin=sha(self.mode_bytes(altered)))

    def test_tampered_headers_and_wrong_crc_even_if_wrapper_rehashed(self):
        central = self.zip.index(b"PK\x01\x02")
        for position, reason in ((6, "ZIP_LOCAL"), (8, "ZIP_LOCAL"),
                                 (14, "ZIP_CRC"),
                                 (central + 16, "ZIP_CENTRAL"), (central + 42, "ZIP_CENTRAL"),
                                 (central + 46, "ZIP_CENTRAL"), (-6, "ZIP_END")):
            with self.subTest(position=position):
                raw = bytearray(self.zip)
                raw[position] ^= 1
                self.reject(reason, bundle(bytes(raw)))

    def test_noncanonical_wrappings_and_truncation(self):
        for raw, reason in ((b"x" + self.zip, "ZIP_LOCAL"), (self.zip + b"x", "ZIP_END"),
                            (self.zip[:-1], "ZIP_TRUNCATED"), (b"x", "ZIP_TRUNCATED")):
            self.reject(reason, bundle(raw))

    def test_limit_applies_to_whole_archive(self):
        with patch.object(gate, "MAX_ZIP", len(self.zip)):
            self.assertEqual(self.check()["members"], 50)
        with patch.object(gate, "MAX_ZIP", len(self.zip) - 1):
            self.reject("ASSET_SIZE")

    def disk(self, raw):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, out = base / "INPUT.sha256", base / "unsigned"
        source.write_bytes(raw)
        out.mkdir()
        for name, data in self.assets.items():
            (out / name).write_bytes(data)
        return source, out

    def test_read_only_directory_refuses_links_and_extras(self):
        source, out = self.disk(self.raw)
        self.assertEqual(gate.from_disk(source, out, **self.options), self.check())
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, self.assets)
        alias = out.parent / "alias"
        alias.symlink_to(out, target_is_directory=True)
        with self.assertRaises(OSError):
            gate.from_disk(source, alias, **self.options)
        (out / ".extra").write_bytes(b"x")
        with self.assertRaisesRegex(gate.Refused, "ASSET_SET"):
            gate.from_disk(source, out, **self.options)
        (out / ".extra").unlink()
        os.link(out / ARM, out.parent / "linked")
        with self.assertRaisesRegex(gate.Refused, "NOT_SINGLE_REGULAR"):
            gate.from_disk(source, out, **self.options)

    def test_cli_nonzero_for_source_conflict_or_invalid_artifact(self):
        raw = inputs(self.ref | {"rc-lifecycle.py": b"QA"})
        source, out = self.disk(raw)
        args = ["checker", str(source), str(out), "--input-pin", sha(raw),
                "--revision", REV, "--mode-pin", self.options["mode_pin"]]
        with patch.object(sys, "argv", args), patch.object(sys, "stdout", StringIO()) as log:
            self.assertEqual(gate.main(), 1)
            self.assertEqual(json.loads(log.getvalue())["source_glob"], "BLOCKED")
        (out / META).write_bytes(b"synthetic-private-data")
        with patch.object(sys, "argv", args), patch.object(sys, "stdout", StringIO()) as log:
            self.assertEqual(gate.main(), 2)
            self.assertEqual(json.loads(log.getvalue())["reason"], "MANIFEST")
            self.assertNotIn("synthetic", log.getvalue())


if __name__ == "__main__":
    unittest.main()
