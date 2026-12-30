"""Offline checks for A024 project dependency evidence."""

import hashlib
import unittest

from autopilot.contracts import ConflictError, ContractError, PolicyError, canonical_json, digest
from autopilot.project_dependencies import (
    DependencyDrift, DependencyError, DependencyRefused, analyze_dependencies,
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class SnapshotTests(unittest.TestCase):
    def test_exact_core_manifest_including_nested_names(self):
        files = {
            "web/package.json": b'{"dependencies":{"react":"19.1.0"}}\r\n',
            "src/main.py": b"pass\n",
            "web/package-lock.json": b"{}",
            "web/tsconfig.json": b"{}",
            "requirements-test.lock": b"test==2 --hash=sha256:" + b"a" * 64,
        }
        expected = {p: sha(files[p]) for p in files if p.startswith("web/")}
        result = analyze_dependencies(files, expected_dependencies=expected)
        self.assertEqual(result["dependencies"], expected)
        self.assertEqual(result["snapshot_sha256"], digest({p: sha(b) for p, b in files.items()}))
        self.assertEqual(result["supplemental"], {"requirements-test.lock": sha(files["requirements-test.lock"])})
        self.assertEqual(result["hash_only"], ["web/package-lock.json", "web/tsconfig.json"])
        self.assertEqual(result["without_lock"], [])

    def test_drift_includes_addition_removal_and_line_endings(self):
        expected = {"requirements.txt": sha(b"demo\n")}
        for files, baseline in [
            ({"requirements.txt": "demo\r\n"}, expected),
            ({"README.md": ""}, expected),
            ({"requirements.txt": "demo\n"}, {}),
        ]:
            with self.subTest(files=files), self.assertRaises(DependencyDrift):
                analyze_dependencies(files, expected_dependencies=baseline)
        self.assertTrue(issubclass(DependencyDrift, ConflictError))

    def test_repeat_order_deduplication_and_detachment(self):
        files = {"main.py": "import other", "other.py": "", "requirements.txt": "b\na\na"}
        first = analyze_dependencies(files)
        encoded = canonical_json(first)
        self.assertEqual([p["name"] for p in first["packages"]], ["a", "b"])
        first["dependencies"].clear()
        first["packages"][0]["name"] = "changed"
        first["python_imports"].clear()
        second = analyze_dependencies(dict(reversed(list(files.items()))))
        self.assertEqual(canonical_json(second), encoded)
        self.assertEqual(second, analyze_dependencies(files))
        self.assertEqual(files["requirements.txt"], "b\na\na")

    def test_empty_selection_fails_but_dependency_free_code_is_valid(self):
        with self.assertRaises(DependencyError):
            analyze_dependencies({})
        result = analyze_dependencies({"empty.py": ""}, expected_dependencies={})
        self.assertEqual(result["dependencies"], {})
        self.assertEqual(result["packages"], [])
        self.assertEqual(result["python_imports"], [])
        self.assertTrue(issubclass(DependencyError, ContractError))

    def test_reject_invalid_types_before_callbacks(self):
        class Trap(dict):
            def items(self):
                raise AssertionError("unexpected callback")

        for value in (None, [], False, Trap({"a": 1}), {1: "x"}, {"x": b"\xff"},
                      {"a": bytearray()}, {"x": "\ud800"}, {"": "x"}):
            with self.subTest(value=value), self.assertRaises(DependencyError):
                analyze_dependencies(value)
        for kwargs in ({"provided_modules": {"sys"}}, {"provided_modules": frozenset({"a.b"})},
                       {"expected_dependencies": {"a": "x"}}, {"expected_dependencies": []}):
            with self.subTest(kwargs=kwargs), self.assertRaises(DependencyError):
                analyze_dependencies({"x": ""}, **kwargs)

    def test_refused_paths_and_binary_do_not_echo_data(self):
        for path in ("/private/a", "../private", "a//b", "a/./b", "C:/outside", "a/..\\b",
                     "a/.git/config", "a/.env.local", "a/secrets/code.py", " a", "a\nb"):
            with self.subTest(path=path), self.assertRaises(DependencyRefused) as exc:
                analyze_dependencies({path: ""})
            self.assertNotIn(path, str(exc.exception))
        with self.assertRaises(DependencyRefused):
            analyze_dependencies({"code.py": b"bad\x00content"})
        self.assertTrue(issubclass(DependencyRefused, PolicyError))

    def test_fail_closed_on_resource_limits_including_duplicates(self):
        for files in ({str(i): "" for i in range(257)}, {"a": "a" * (1024 * 1024 + 1)},
                      {"requirements.txt": "one\n" * 4097}):
            with self.assertRaises(DependencyRefused):
                analyze_dependencies(files)


class DeclarationTests(unittest.TestCase):
    def test_pep621_groups_and_unevaluated_marker(self):
        project = """
[project]
dependencies = ["My_pkg.Example[cli]>=1.1,<2; python_version < '3.12'"]
[project.optional-dependencies]
Dev_Tools = ["ruff"]
[build-system]
requires = ["wheel>=1"]
"""
        result = analyze_dependencies({"pyproject.toml": project})
        self.assertEqual([(p["group"], p["name"], p["constraint"], p["marker"])
                          for p in result["packages"]], [
            ("build", "wheel", ">=1", ""),
            ("optional:dev-tools", "ruff", "", ""),
            ("runtime", "my-pkg-example", "[cli]>=1.1,<2", "python_version < '3.12'"),
        ])
        self.assertEqual(result["without_lock"], ["pyproject.toml"])

    def test_hashed_python_lock_and_continuation(self):
        hashes = "--hash=sha256:" + "1" * 64 + " --hash=sha256:" + "2" * 64
        result = analyze_dependencies({
            "requirements.txt": "# note\nfoo==1 \\\n   " + hashes + "\nbar  # comment\n",
            "requirements.lock": "foo==1 " + hashes,
            "other/requirements.txt": "foo",
        })
        self.assertEqual(result["without_lock"], ["other/requirements.txt"])
        self.assertIn({"path": "requirements.lock", "ecosystem": "python", "group": "locked",
                       "name": "foo", "constraint": "==1", "marker": ""}, result["packages"])
        self.assertNotIn("--hash", canonical_json(result))

    def test_node_scopes_scripts_ignored_and_key_order_irrelevant(self):
        first = '{"dependencies":{"@scope/a":"^1","b":"*"},"devDependencies":{"ts":"~5"},' \
                '"scripts":{"prepare":"untrusted script"}}'
        second = '{"devDependencies":{"ts":"~5"},"dependencies":{"b":"*","@scope/a":"^1"}}'
        result = analyze_dependencies({"ui/package.json": first})
        self.assertEqual(result["packages"], analyze_dependencies({"ui/package.json": second})["packages"])
        self.assertEqual([p["name"] for p in result["packages"]], ["@scope/a", "b", "ts"])
        self.assertNotIn("untrusted script", canonical_json(result))

    def test_cargo_and_go_groups(self):
        result = analyze_dependencies({
            "Cargo.toml": '[dependencies]\nrenamed={package="actual",version="1.0"}\n'
                          '[dev-dependencies]\nmore="2"',
            "Cargo.lock": "version = 3",
            "api/go.mod": "module example\nrequire (\n example.org/a v1.2.3 // indirect\n)\n"
                          "require example.org/b v2.0.0\n",
        })
        self.assertEqual([(p["group"], p["name"]) for p in result["packages"]], [
            ("dependencies", "actual"), ("dev-dependencies", "more"),
            ("direct", "example.org/b"), ("indirect", "example.org/a"),
        ])
        self.assertEqual(result["without_lock"], ["api/go.mod"])

    def test_no_includes_paths_overrides_or_dynamic_resolution(self):
        for path, data in [
            ("requirements.txt", "-r other.txt"),
            ("requirements-dev.txt", "demo @ file:../outside"),
            ("pyproject.toml", '[project]\ndynamic=["dependencies"]'),
            ("package.json", '{"dependencies":{"demo":"file:../outside"}}'),
            ("Cargo.toml", '[dependencies]\ndemo={path="../outside"}'),
            ("go.mod", "replace example.org/a => ../outside"),
        ]:
            with self.subTest(path=path), self.assertRaises(DependencyRefused) as exc:
                analyze_dependencies({path: data})
            self.assertNotIn("outside", str(exc.exception))

    def test_malformed_manifests_do_not_return_partial_results(self):
        for path, data in [
            ("requirements.lock", "# no pins"),
            ("requirements.lock", "demo==1 --hash=sha256:abc"),
            ("requirements.txt", "demo>="),
            ("pyproject.toml", "[project"),
            ("pyproject.toml", '[project]\ndependencies="not an array"'),
            ("package.json", '{"dependencies":{},"dependencies":{}}'),
            ("package.json", '{"dependencies":{"name":false}}'),
            ("Cargo.toml", "[dependencies]\na=1"),
            ("go.mod", "require (\n example.org/a v1.0.0"),
        ]:
            with self.subTest(path=path), self.assertRaises(DependencyError):
                analyze_dependencies({"ok.py": "import os", path: data})


class PythonEvidenceTests(unittest.TestCase):
    def test_local_imports_in_src_layout_and_explicit_target_modules(self):
        result = analyze_dependencies({
            "main.py": "import pkg.util as u\nfrom pkg import child\nimport known.sub, absent\n",
            "src/pkg/child.py": "from . import util\nfrom .missing import value",
            "src/pkg/util.py": "raise AssertionError('not executed')",
            "src/pkg/__init__.py": "",
        }, provided_modules=frozenset({"known", "pkg"}))
        self.assertEqual([(p["line"], p["name"], p["kind"], p["target"])
                          for p in result["python_imports"]], [
            (1, "pkg.util", "local", "src/pkg/util.py"),
            (2, "pkg", "local", "src/pkg/child.py"),
            (3, "absent", "missing", None),
            (3, "known.sub", "provided", None),
            (1, ".util", "local", "src/pkg/util.py"),
            (2, ".missing", "unresolved_relative", None),
        ])

    def test_no_host_lookup_or_distribution_guess(self):
        files = {"main.py": "import sys\n# import fake\nx = 'import ignored'",
                 "requirements.txt": "sys"}
        self.assertEqual(analyze_dependencies(files)["python_imports"], [
            dict(path="main.py", line=1, name="sys", kind="unverified", target=None)])
        verified = analyze_dependencies(files, provided_modules=frozenset())
        self.assertEqual(verified["python_imports"][0]["kind"], "missing")

    def test_invalid_source_hides_filename_and_line(self):
        with self.assertRaises(DependencyError) as exc:
            analyze_dependencies({"internal/module.py": "import private.name !"})
        self.assertNotIn("internal", str(exc.exception))
        self.assertNotIn("private", str(exc.exception))


if __name__ == "__main__":
    unittest.main()
