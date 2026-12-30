"""J9/3: standalone source boundary, not a wheel, install or live acceptance.

Run against a disposable copy with python3 -I -B -S -m unittest discover.
No per-user settings, distribution database, subprocess or transport is needed.
"""

import ast
from contextlib import contextmanager
import importlib.util
import inspect
import json
from pathlib import Path
import sys
import tomllib
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / "bridge"
MODULES = {"__init__.py", "_protocol.py", "_service.py"}
EXPORTS = {"Backend", "Reply", "Request", "Session", "create_bridge"}
SYNTHETIC = "c" * 64  # Published-format test fixture; never a deployment value.
HEADERS = {"Authorization": "Bearer " + SYNTHETIC}
LOCAL_IMPORTS = {"_service", "_protocol"}
STANDARD = {"collections.abc", "dataclasses", "hashlib", "hmac", "json", "re",
            "threading", "time", "typing"}


def check_imports():
    """Review direct dependencies before loading the three public sources."""
    for name in sorted(MODULES):
        path = PACKAGE / name
        if PACKAGE.is_symlink() or path.is_symlink():
            raise AssertionError("indirect public package source")
        for node in ast.walk(ast.parse(path.read_bytes(), filename=name)):
            if isinstance(node, ast.Import):
                valid = all(alias.name in STANDARD for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    names = {node.module} if node.module else {a.name for a in node.names}
                    valid = node.level == 1 and names <= LOCAL_IMPORTS
                else:
                    valid = node.module in STANDARD
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                valid = node.func.id not in {"open", "__import__", "eval", "exec"}
            else:
                continue
            if not valid:
                raise AssertionError(f"unreviewed dependency at {name}:{node.lineno}")


@contextmanager
def standalone(name):
    """Import the reviewed path under a fresh name, never a cached 'bridge'."""
    check_imports()
    prefix = name + "."
    if any(n == name or n.startswith(prefix) for n in sys.modules):
        raise AssertionError("standalone namespace already in use")
    spec = importlib.util.spec_from_file_location(name, PACKAGE / "__init__.py")
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    try:
        spec.loader.exec_module(package)
        yield package
    finally:
        for n in tuple(sys.modules):
            if n == name or n.startswith(prefix):
                del sys.modules[n]


def configured(package, model):
    class DiscoveryOnly:
        sessions = (package.Session(
            "fixture-session", "fixture-profile", "fixture-chat", "fixture-window",
            "fixture-plugin", "https://fixture.test", "https://fixture.test/fixture-chat",
            model,
        ),)

        def reserve(self, *args, **kwargs):
            raise AssertionError("discovery cannot trigger backend work")

        ready = complete = reserve

    return package.create_bridge(token=SYNTHETIC, backend=DiscoveryOnly())


class PublicBridgeSource(unittest.TestCase):
    def models(self, app):
        code, _, body = app.handle("GET", "/v1/models", HEADERS.copy(), b"")
        self.assertEqual(code, 200)
        return json.loads(body)

    def test_only_reviewed_inputs_can_enter_the_source_build(self):
        self.assertFalse(PACKAGE.is_symlink())
        entries = {p.name: p for p in PACKAGE.iterdir() if p.name != "__pycache__"}
        self.assertEqual(entries.keys(), MODULES | {"README.md", "pyproject.toml"})
        self.assertTrue(all(not p.is_symlink() and p.is_file() for p in entries.values()))
        spec = tomllib.loads(entries["pyproject.toml"].read_text(encoding="utf-8"))
        self.assertEqual(spec.keys(), {"project", "build-system", "tool"})
        self.assertEqual(spec["build-system"], {
            "build-backend": "setuptools.build_meta",
            "requires": ["setuptools>=65", "wheel"],
        })
        self.assertEqual(spec["tool"], {"setuptools": {
            "packages": ["bridge"], "package-dir": {"bridge": "."},
            "include-package-data": False,
        }})
        project = spec["project"]
        self.assertEqual(project.keys(), {"name", "version", "requires-python",
                                         "dependencies", "readme", "description"})
        self.assertEqual((project["name"], project["version"], project["requires-python"]),
                         ("dot-sandbox-bridge", "0.1.0", ">=3.11"))
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["readme"], "README.md")

    def test_import_resolves_only_the_three_reviewed_modules(self):
        with standalone("_j9_3_probe") as api:
            names = {k: Path(v.__file__).resolve() for k, v in tuple(sys.modules.items())
                     if k == api.__name__ or k.startswith(api.__name__ + ".")}
            self.assertEqual(names, {
                api.__name__: PACKAGE / "__init__.py",
                api.__name__ + "._protocol": PACKAGE / "_protocol.py",
                api.__name__ + "._service": PACKAGE / "_service.py",
            })
            self.assertEqual(set(api.__all__), EXPORTS)
            self.assertEqual({k for k in vars(api) if not k.startswith("_")}, EXPORTS)

    def test_no_default_personal_backend_or_ambient_configuration(self):
        with standalone("_j9_3_probe") as api:
            params = inspect.signature(api.create_bridge).parameters
            self.assertEqual(set(params), {"token", "backend"})
            for param in params.values():
                self.assertIs(param.default, inspect.Parameter.empty)
                self.assertIs(param.kind, inspect.Parameter.KEYWORD_ONLY)
            with self.assertRaises(TypeError):
                api.create_bridge(token=SYNTHETIC)
            with self.assertRaises(TypeError):
                api.create_bridge(backend=None)
            app = api.create_bridge(token=SYNTHETIC, backend=None)
            self.assertEqual(app.handle("GET", "/v1/models", {}, b"")[0], 401)
            self.assertEqual(self.models(app), {"object": "list", "data": []})
            headers = dict(HEADERS, **{"Content-Type": "application/json",
                                      "X-Session-ID": "fixture-session",
                                      "X-Request-ID": "fixture-request"})
            body = b'{"model":"sample","messages":[{"role":"user","content":"fixture"}]}'
            code, _, raw = app.handle("POST", "/v1/chat/completions", headers, body)
            self.assertEqual((code, json.loads(raw)["error"]["code"]),
                             (503, "not_configured"))

    def test_discovery_exposes_only_the_explicit_local_label_per_handler(self):
        with standalone("_j9_3_probe") as api:
            first = configured(api, "first")
            second = configured(api, "second")
            empty = api.create_bridge(token=SYNTHETIC, backend=None)
            for app, model in ((first, "first"), (second, "second"), (first, "first")):
                self.assertEqual(self.models(app), {"object": "list", "data": [
                    {"object": "model", "id": model, "created": 0, "owned_by": "local"}
                ]})
                self.assertEqual(self.models(empty), {"object": "list", "data": []})

    def test_fresh_load_does_not_inherit_the_first_handlers_sessions(self):
        with standalone("_j9_3_first") as first:
            active = configured(first, "one")
            self.assertEqual(self.models(active)["data"][0]["id"], "one")
            with standalone("_j9_3_second") as second:
                self.assertIsNot(first.Session, second.Session)
                empty = second.create_bridge(token=SYNTHETIC, backend=None)
                self.assertEqual(self.models(empty), {"object": "list", "data": []})
            self.assertEqual(self.models(active)["data"][0]["id"], "one")
