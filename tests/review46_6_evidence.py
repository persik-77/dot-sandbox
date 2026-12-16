"""Independent A098/A100 evidence checks (reviewer-side, not a product API).

Use unittest discovery for the synthetic controls. Invoke this file with
'check TRUSTED.json BASE.sum CANDIDATE.sum REVIEW.json LOGS FIRST SECOND'
only on explicitly approved, read-only evidence. It never imports candidate
code, starts a build, extracts an archive, signs or publishes anything.
A structurally consistent packet is not proof of reviewer identity or live use.
"""
import argparse
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import unittest
import zipfile


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def decode(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    require(type(obj) is dict, "expected a JSON object")
    return obj


def inventory(raw):
    """Parse the same strict, two-space SHA256SUMS format as the supplied base."""
    table = {}
    for line in raw.decode("utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        require(sep and re.fullmatch(r"[a-f0-9]{64}", digest), "bad SHA-256 row")
        require(name and name not in table and "\\" not in name
                and all(part not in ("", ".", "..") for part in name.split("/")),
                "invalid or repeated manifest name")
        table[name] = digest
    require(table, "empty inventory")
    return table


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value)


def review(trust, base, candidate, packet, logs):
    """Correlate an independently frozen review policy with exact changed bytes."""
    before, after = inventory(base), inventory(candidate)
    for field in ("base_revision", "revision"):
        require(re.fullmatch(r"[0-9a-f]{40}", trust[field]), "full commit ID required")
    require(trust["revision"] != trust["base_revision"], "no new commit")
    require(sha(base) == trust["base_manifest"] and
            sha(candidate) == trust["candidate_manifest"], "snapshot changed")
    for field in ("revision", "base_revision", "base_manifest", "candidate_manifest"):
        require(packet[field] == trust[field], "stale review")
    authors = trust["authors"]
    require(type(authors) is list and authors and all(valid_id(x) for x in authors)
            and valid_id(packet["reviewer"]) and packet["reviewer"].casefold()
            not in {x.casefold() for x in authors}, "not independent")
    protected = trust["protected"]
    require(type(protected) is list and protected, "no protected checks")
    for name in set(protected) | {k for k in before if k.startswith("tests/")}:
        require(name in before and before[name] == after.get(name), "old checks changed")
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    require(changed and type(packet["changes"]) is dict and
            set(packet["changes"]) == changed, "incomplete change coverage")
    for name in sorted(changed):
        row = packet["changes"][name]
        require(row["old"] == before.get(name) and row["new"] == after.get(name),
                "reviewed different bytes")
        require(row["decision"] == "PASSED" and isinstance(row["finding"], str)
                and row["finding"].strip(), "unresolved review")
    mandatory = trust["required"]
    require(type(mandatory) is dict and all(valid_id(k) for k in mandatory)
            and set(mandatory.values()) == {"offline", "live"}, "missing test plan")
    require(type(packet["checks"]) is dict and set(packet["checks"]) == set(mandatory)
            and set(logs) == set(mandatory), "missing or extra check")
    for ident, kind in mandatory.items():
        row = packet["checks"][ident]
        require(row["kind"] == kind and row["revision"] == trust["revision"]
                and row["status"] == "PASSED", "mode, result or revision mismatch")
        require(type(row["executed"]) is int and row["executed"] > 0
                and type(row["skipped"]) is int and row["skipped"] == 0,
                "empty run or skipped checks")
        require(logs[ident].strip() and sha(logs[ident]) == row["log_sha256"],
                "empty or stale evidence log")
    return after


ARCHES = ("amd64", "arm64")
NAMES = {"manifest.json", *(f"dot-sandbox-linux-{a}.zip" for a in ARCHES)}
MAX_SIZE = 64 * 1024 * 1024


def compare_builds(trust, candidate, first, second):
    """Compare two independent unsigned updater outputs to a reviewer inventory."""
    require(set(first) == set(second) == NAMES and first == second, "build drift")
    manifest = decode(first["manifest.json"])
    require(set(manifest) == {"revision", "version", "settings_schema", "sha256"}
            and manifest["revision"] == trust["revision"]
            and manifest["version"] == trust["version"]
            and type(manifest["settings_schema"]) is int and manifest["settings_schema"] == 1
            and set(manifest["sha256"]) == set(ARCHES), "manifest mismatch")
    modes = trust["package"]
    require(type(modes) is dict and modes and set(modes) <= set(candidate),
            "unapproved package inventory")
    for arch in ARCHES:
        content = first[f"dot-sandbox-linux-{arch}.zip"]
        require(0 < len(content) <= MAX_SIZE and
                sha(content) == manifest["sha256"][arch], "artifact hash mismatch")
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            require(z.namelist() == sorted(modes), "archive entries mismatch")
            require(sum(i.file_size for i in z.infolist()) <= MAX_SIZE, "archive size")
            for item in z.infolist():
                name = item.filename
                require(item.compress_type == zipfile.ZIP_STORED
                        and item.date_time == (1980, 1, 1, 0, 0, 0)
                        and item.create_system == 3 and modes[name] in ("100644", "100755")
                        and item.external_attr >> 16 == int(modes[name], 8),
                        "archive metadata mismatch")
                require(sha(z.read(item)) == candidate[name], "packaged bytes mismatch")
    return sha(first["manifest.json"])


def read_asset(path):
    require(not path.is_symlink() and path.is_file()
            and path.stat().st_size <= MAX_SIZE, "regular input required")
    return path.read_bytes()


def snapshot(root, raw, expected_digest):
    """Check a complete, explicitly supplied export (no .git or generated files)."""
    require(sha(raw) == expected_digest, "untrusted inventory")
    require(root.is_dir() and not root.is_symlink(), "snapshot directory required")
    approved = inventory(raw)
    seen = set()
    for path in root.rglob("*"):
        require(not path.is_symlink(), "nonregular snapshot member")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        require(path.is_file() and name in approved, "unlisted snapshot member")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(digest == approved[name], "snapshot member changed: " + name)
        seen.add(name)
    require(seen == set(approved), "incomplete snapshot")
    return len(seen)


def check_snapshot(args):
    p = argparse.ArgumentParser(description="Compare clean export with a trusted SHA256SUMS.")
    p.add_argument("tree", type=Path)
    p.add_argument("manifest", type=Path)
    p.add_argument("expected_digest")
    opt = p.parse_args(args)
    count = snapshot(opt.tree, read_asset(opt.manifest), opt.expected_digest)
    print(f"Snapshot verified: {count} regular files")


def materials(folder):
    require(folder.is_dir() and not folder.is_symlink(), "build directory required")
    filenames = {p.name for p in folder.iterdir()}
    require(filenames in (NAMES, NAMES | {"SHA256SUMS"}), "bad output inventory")
    data = {n: read_asset(folder / n) for n in NAMES}
    if "SHA256SUMS" in filenames:
        require(inventory(read_asset(folder / "SHA256SUMS")) ==
                {n: sha(v) for n, v in data.items()}, "incorrect sidecar")
    return data


def check(args):
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("trusted", "base", "candidate", "review", "logs", "first", "second"):
        p.add_argument(name, type=Path)
    opt = p.parse_args(args)
    trust = decode(read_asset(opt.trusted))
    packet = decode(read_asset(opt.review))
    require(opt.logs.is_dir() and not opt.logs.is_symlink()
            and all(valid_id(k) for k in trust["required"]), "bad log directory or IDs")
    logs = {k: read_asset(opt.logs / (k + ".log")) for k in trust["required"]}
    actual = review(trust, read_asset(opt.base), read_asset(opt.candidate), packet, logs)
    require(not opt.first.samefile(opt.second), "two different output directories required")
    one, two = materials(opt.first), materials(opt.second)
    for name in NAMES:
        require(not (opt.first / name).samefile(opt.second / name), "same artifact reused")
    digest = compare_builds(trust, actual, one, two)
    print("A098/A100 evidence consistent; human sign-off still required:", digest)


class EvidenceControls(unittest.TestCase):
    """Synthetic, in-memory controls. No candidate execution and no live claims."""
    def setUp(self):
        old = sha(b"old")
        self.base = f"{old}  dot\n{sha(b'check')}  tests/stable.py\n".encode()
        self.candidate = self.base.replace(old.encode(), sha(b"new").encode())
        self.trust = dict(base_revision="1" * 40, revision="2" * 40,
                          base_manifest=sha(self.base), candidate_manifest=sha(self.candidate),
                          authors=["author"], protected=["tests/stable.py"],
                          required={"offline_1": "offline", "host_1": "live"},
                          version="0.4.0", package={"dot": "100755"})
        self.packet = {k: self.trust[k] for k in
                       ("base_revision", "revision", "base_manifest", "candidate_manifest")}
        self.logs = {k: ("synthetic " + k).encode() for k in self.trust["required"]}
        self.packet.update(reviewer="independent", changes={"dot": {
            "old": old, "new": sha(b"new"), "decision": "PASSED",
            "finding": "Fixture contents compared against expected bytes."}},
            checks={k: dict(kind=kind, revision=self.trust["revision"], status="PASSED",
                            executed=1, skipped=0, log_sha256=sha(self.logs[k]))
                    for k, kind in self.trust["required"].items()})

    def verify(self):
        return review(self.trust, self.base, self.candidate, self.packet, self.logs)

    def builds(self, data=b"new", mode="100755", member="dot", revision=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            info = zipfile.ZipInfo(member)
            info.create_system = 3
            info.external_attr = int(mode, 8) << 16
            z.writestr(info, data)
        payload = buf.getvalue()
        m = dict(revision=revision or self.trust["revision"], version="0.4.0",
                 settings_schema=1, sha256={k: sha(payload) for k in ARCHES})
        return {"manifest.json": json.dumps(m, sort_keys=True).encode(),
                **{f"dot-sandbox-linux-{k}.zip": payload for k in ARCHES}}

    def test_snapshot_rejects_bad_anchor_before_opening_files(self):
        with self.assertRaisesRegex(ValueError, "untrusted inventory"):
            snapshot(Path(__file__).parent, self.base, "0" * 64)

    def test_wrong_version_and_checksum_are_rejected(self):
        for field, value in (("version", "changed"), ("settings_schema", True),
                             ("sha256", {"amd64": "0" * 64, "arm64": "0" * 64})):
            data = self.builds()
            m = decode(data["manifest.json"])
            m[field] = value
            data["manifest.json"] = json.dumps(m).encode()
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_builds(self.trust, self.verify(), data, data)

    def test_exact_review_and_repeated_builds(self):
        self.assertEqual(len(compare_builds(self.trust, self.verify(),
                                           self.builds(), self.builds())), 64)

    def test_unrelated_or_incomplete_review(self):
        for key, value in (("reviewer", "Author"), ("changes", {}),
                           ("revision", "3" * 40), ("checks", {})):
            with self.subTest(field=key), self.assertRaises(ValueError):
                review(self.trust, self.base, self.candidate, dict(self.packet, **{key: value}),
                       self.logs)

    def test_stale_log_and_disputed_changes(self):
        self.logs["host_1"] += b" changed"
        with self.assertRaisesRegex(ValueError, "evidence log"):
            self.verify()
        self.logs["host_1"] = b"synthetic host_1"
        self.packet["changes"]["dot"]["decision"] = "INCONCLUSIVE"
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.verify()

    def test_all_required_runs_real_classification_nonempty_and_current(self):
        for field, value in (("kind", "offline"), ("skipped", 1), ("executed", 0),
                             ("executed", True), ("status", "NOT_RUN"),
                             ("status", "UNAVAILABLE"), ("status", "INCONCLUSIVE"),
                             ("status", "FAILED"), ("revision", "0" * 40)):
            packet = deepcopy(self.packet)
            packet["checks"]["host_1"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                review(self.trust, self.base, self.candidate, packet, self.logs)

    def test_stale_candidate_and_modified_protected_check(self):
        self.candidate = self.candidate.replace(sha(b"check").encode(), sha(b"edit").encode())
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.verify()
        self.trust["candidate_manifest"] = self.packet["candidate_manifest"] = sha(self.candidate)
        with self.assertRaisesRegex(ValueError, "old checks"):
            self.verify()

    def test_duplicate_fields_and_duplicate_or_empty_inventories(self):
        with self.assertRaises(ValueError):
            decode(b'{"checks": {}, "checks": {}}')
        for raw in (b"", self.base + self.base, b"not a digest  name\n"):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                inventory(raw)

    def test_added_and_removed_paths_require_explicit_review(self):
        self.candidate = (self.candidate.splitlines(keepends=True)[1]
                          + f"{sha(b'new')}  app\n".encode())
        self.trust["candidate_manifest"] = self.packet["candidate_manifest"] = sha(self.candidate)
        with self.assertRaisesRegex(ValueError, "coverage"):
            self.verify()
        old = self.packet["changes"]["dot"]
        self.packet["changes"] = {"dot": dict(old, new=None), "app": dict(old, old=None)}
        self.assertIn("app", self.verify())

    def test_matching_untrusted_archives_are_not_enough(self):
        for kwargs in ({"mode": "100644"}, {"data": b"other"},
                       {"member": "unlisted"}, {"revision": "4" * 40}):
            with self.subTest(case=kwargs), self.assertRaises(ValueError):
                compare_builds(self.trust, self.verify(), self.builds(**kwargs),
                               self.builds(**kwargs))

    def test_nonrepeatable_and_missing_artifacts(self):
        one, two = self.builds(), self.builds()
        two["manifest.json"] += b"\n"
        with self.assertRaisesRegex(ValueError, "build drift"):
            compare_builds(self.trust, self.verify(), one, two)
        del one["dot-sandbox-linux-arm64.zip"]
        with self.assertRaisesRegex(ValueError, "build drift"):
            compare_builds(self.trust, self.verify(), one, one)


if __name__ == "__main__":
    if sys.argv[1:2] in (["check"], ["snapshot"]):
        try:
            selected = check_snapshot if sys.argv[1] == "snapshot" else check
            selected(sys.argv[2:])
        except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as exc:
            print("A098/A100: evidence not accepted:", exc, file=sys.stderr)
            raise SystemExit(1)
    else:
        unittest.main()
