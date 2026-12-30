"""A048: source inventory and in-memory lifecycle, not pip or a built wheel."""

import ast
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tomllib
import unittest
from zipfile import ZipFile, ZipInfo

from autopilot.bridge_acceptance import (
    InstallConflict, InstallRefused, Models, Release, Snapshot, check_clean_install,
)
from bridge import Session, create_bridge


PACKAGE = Path(__file__).resolve().parents[1] / "bridge"
MODULES = ("__init__.py", "_protocol.py", "_service.py")
FIXTURE = "b" * 64


def inventory(files):
    return tuple(sorted((name, sha256(data).hexdigest()) for name, data in files.items()))


def source_fixture():
    # Deterministic archive of the exact reviewed Python modules. Not a wheel.
    payload = {"bridge/" + name: (PACKAGE / name).read_bytes() for name in MODULES}
    source = BytesIO()
    with ZipFile(source, "w") as archive:
        for name, data in payload.items():
            archive.writestr(ZipInfo(name), data)
    artifact = source.getvalue()
    release = Release("dot-sandbox-bridge", "0.1.0", sha256(artifact).hexdigest(), inventory(payload))
    return artifact, release


class DiscoveryOnly:
    sessions = (Session("one", "profile", "chat", "window", "plugin", "https://example.test",
                        "https://example.test/c/1", "fixture"),)

    def reserve(self, *args, **kwargs):
        raise AssertionError("discovery cannot reserve a chat")

    ready = complete = reserve


class MemoryTarget:
    """Synthetic target tracks installed bytes independently of each receipt."""

    def __init__(self):
        self.payload = {}
        self.installed = None
        self.app = None
        self.claims = set()
        self.probes = []
        self.after_uninstall_residue = False
        self.wrong_authorization = False

    def reserve(self, run_id, pin):
        if run_id in self.claims:
            return False
        self.claims.add(run_id)
        return True

    def inspect(self, request):
        return Snapshot(
            request.request_id, request.run_id, True, True, True, False, False,
            request.run_id if self.installed else None, self.installed,
            inventory(self.payload), self.app is not None, getattr(self.app, "bind", None),
            getattr(self.app, "auth_required", None),
        )

    def install(self, request, artifact):
        if self.installed or self.payload:
            raise PermissionError
        with ZipFile(BytesIO(artifact)) as archive:
            self.payload = {name: archive.read(name) for name in archive.namelist()}
        self.installed = ("dot-sandbox-bridge", "0.1.0", sha256(artifact).hexdigest())
        return request.request_id

    def start(self, request):
        if (self.app or not self.installed or inventory(self.payload) != request.release.files
                or request.bind != "127.0.0.1" or not request.offline or not request.auth_required):
            raise PermissionError
        self.app = create_bridge(token=FIXTURE, backend=DiscoveryOnly())
        return request.request_id

    def models(self, request, *, authorized):
        headers = {"Authorization": "Bearer " + FIXTURE} if authorized else {}
        if self.wrong_authorization:
            headers = {}
        code, _, data = self.app.handle("GET", "/v1/models", headers, b"")
        self.probes.append(code)
        ids = tuple(m["id"] for m in json.loads(data).get("data", []))
        return Models(request.request_id, code, ids)

    def stop(self, request):
        self.app = None
        return request.request_id

    def uninstall(self, request):
        if self.app is not None:
            raise PermissionError
        self.installed = None
        if not self.after_uninstall_residue:
            self.payload.clear()
        return request.request_id

    def trial(self, *, change_artifact=False):
        artifact, release = source_fixture()
        return check_clean_install(
            run_id="bridge46", release=release,
            artifact=artifact + b"changed" if change_artifact else artifact,
            signature=b"synthetic approval",
            verify_signature=lambda msg, sig: (msg, sig) == (release.signed_message(), b"synthetic approval"),
            reserve=self.reserve, adapter=self, clock_ms=lambda: 1,
        )


class Packaging(unittest.TestCase):
    def test_explicit_self_contained_package_layout(self):
        manifest = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["build-system"]["build-backend"], "setuptools.build_meta")
        project = manifest["project"]
        self.assertEqual((project["name"], project["version"]), ("dot-sandbox-bridge", "0.1.0"))
        self.assertEqual(project["requires-python"], ">=3.11")
        self.assertEqual(project["dependencies"], [])
        self.assertNotIn("scripts", project)
        self.assertEqual(project["readme"], "README.md")
        self.assertTrue((PACKAGE / "README.md").is_file())
        self.assertEqual(manifest["tool"]["setuptools"], {
            "packages": ["bridge"], "package-dir": {"bridge": "."}, "include-package-data": False,
        })
        self.assertEqual(tuple(sorted(p.name for p in PACKAGE.glob("*.py"))), MODULES)
        allowed = {"collections", "dataclasses", "hashlib", "hmac", "json", "re", "threading",
                   "time", "typing"}
        for name in MODULES:
            module = PACKAGE / name
            self.assertFalse(module.is_symlink())
            for node in ast.walk(ast.parse(module.read_bytes())):
                if isinstance(node, ast.Import):
                    self.assertTrue(all(alias.name.split(".")[0] in allowed for alias in node.names))
                if isinstance(node, ast.ImportFrom) and not node.level:
                    self.assertIn(node.module.split(".")[0], allowed)

    def test_real_discovery_in_simulated_clean_cycle_and_no_replay(self):
        target = MemoryTarget()
        report = target.trial()
        self.assertEqual((report.status, report.cleanup, report.model_count), ("PASSED", "PASSED", 1))
        self.assertEqual(target.probes, [401, 200])
        self.assertEqual(report.steps[-4:], ("stop", "stopped", "uninstall", "removed"))
        self.assertFalse(target.payload or target.installed or target.app)
        with self.assertRaises(InstallConflict):
            target.trial()
        self.assertEqual(target.probes, [401, 200])

    def test_modified_artifact_rejected_before_claim(self):
        target = MemoryTarget()
        with self.assertRaises(InstallConflict):
            target.trial(change_artifact=True)
        self.assertFalse(target.claims or target.payload or target.probes)

    def test_failed_authorized_probe_is_not_clean_install_success(self):
        target = MemoryTarget()
        target.wrong_authorization = True
        with self.assertRaises(InstallRefused) as failure:
            target.trial()
        self.assertEqual(failure.exception.cleanup, "PASSED")
        self.assertEqual(target.probes, [401, 401])
        self.assertFalse(target.payload or target.installed or target.app)

    def test_residue_after_acknowledged_uninstall_is_not_success(self):
        target = MemoryTarget()
        target.after_uninstall_residue = True
        with self.assertRaises(InstallConflict) as failure:
            target.trial()
        self.assertEqual(failure.exception.cleanup, "INCONCLUSIVE")
        self.assertTrue(target.payload)
