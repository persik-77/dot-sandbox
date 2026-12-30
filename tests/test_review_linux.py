"""A092: offline Linux launcher review. No execution of candidate code.

Copy this file under tests/ in a disposable tree of the candidate. Run:
    python3 -IB -m unittest discover -s tests -p 'test_review46_2*.py' -v

These white-box checks cover the documented v0.4 checkout and managed
launcher routes. If the interface changes, inspect the new contract; do
not treat an obsolete source-shape check as proof of a runtime defect.
No install, uninstall, network access, package manager or Docker call.
"""

import ast
from pathlib import Path
import re
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[1]


def source(name):
    path = ROOT / name
    if not path.is_file() or path.is_symlink() or path.resolve() != path:
        raise ValueError(f"missing regular candidate input: {name}")
    return path.read_text(encoding="utf-8")


def calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and ast.unparse(n.func) == name]


def strings(tree):
    return {n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def function(tree, name):
    found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    if len(found) != 1:
        raise ValueError("expected one definition: " + name)
    return found[0]


def managed_install(text):
    # Parse the shell's final quoted Python argument as data, never as code.
    match = re.search(r'(?m)^exec\s+"\$python_bin"\s+', text)
    if not match:
        raise ValueError("managed installer is not identifiable")
    argv = shlex.split(text[match.start():], posix=True)
    if len(argv) != 5 or argv[:4] != ["exec", "$python_bin", "-IB", "-c"]:
        raise ValueError("unexpected installer dispatch")
    return ast.parse(argv[-1])


def checkout_exclusive(tree):
    opens = calls(tree, "os.open")
    if len(opens) != 1 or len(opens[0].args) < 2:
        return False

    def flags(node):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return flags(node.left) | flags(node.right)
        return {ast.unparse(node)}

    found = flags(opens[0].args[1])
    return {"os.O_CREAT", "os.O_EXCL", "os.O_WRONLY"} <= found


def managed_exclusive(tree):
    modes = [n.args[0] for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "open" and n.args]
    return (len(modes) == 1 and isinstance(modes[0], ast.Constant)
            and modes[0].value == "x")


class LinuxLauncherContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sh = source("install.sh")
        cls.launch = source("dot-sandbox")
        cls.embedded = managed_install(cls.sh)
        setup = ast.parse(source("setup_cli.py"))
        cls.setup = function(setup, "main")
        cls.checkout = function(setup, "install_cli")

    def test_native_architecture_mapping(self):
        tree = ast.parse(source("core.py"))
        entries = [ast.literal_eval(n.value) for n in tree.body
                   if isinstance(n, ast.Assign)
                   and any(isinstance(x, ast.Name) and x.id == "ARCHES" for x in n.targets)]
        self.assertEqual(len(entries), 1)
        for host, label in (("x86_64", "amd64"), ("aarch64", "arm64")):
            with self.subTest(host=host):
                self.assertEqual(entries[0].get(host), label)
        self.assertTrue(calls(self.setup, "platform.machine"))
        self.assertTrue(calls(self.setup, "platform.system"))
        self.assertIn("Linux", strings(self.setup))

    def test_supported_python_and_explicit_failure(self):
        for name, shell in [("managed", self.sh), ("checkout", self.launch)]:
            with self.subTest(name=name):
                self.assertRegex(shell, r"(?m)^\s*for candidate in\s+python3\b.*\bpython3\.11\b")
                self.assertRegex(shell, r"sys\.version_info\s*<\s*\(3,\s*11\)")
                self.assertRegex(shell, r"(?m)^\s*exit 127\s*$")

    def test_distinct_routes_and_argument_forwarding(self):
        managed = strings(self.embedded)
        self.assertIn("updater.py", managed)
        self.assertTrue(calls(self.embedded, "shlex.join"))
        self.assertTrue(any('"$@"' in s for s in managed))
        self.assertIn("dot-sandbox", strings(self.checkout))
        self.assertTrue(calls(self.checkout, "shlex.quote"))
        self.assertTrue(any('"$@"' in s for s in strings(self.checkout)))
        self.assertRegex(self.launch, r'(?m)^entry=\$here/dot\.py$')
        self.assertRegex(self.launch, r'(?m)^\s*exec .*"\$entry" "\$@"\s*$')
        updater = ast.parse(source("updater.py"))
        self.assertIn("dot.py", strings(updater))
        self.assertTrue(calls(updater, "os.execv"))
        self.assertIn("--version", strings(ast.parse(source("dot.py"))))

    def test_existing_user_command_cannot_be_overwritten_by_creation(self):
        self.assertTrue(managed_exclusive(self.embedded))
        self.assertTrue(checkout_exclusive(self.checkout))
        self.assertIn(".local/bin", strings(self.embedded))
        self.assertIn(".local/bin", strings(self.setup))

    def test_user_route_refuses_root_before_create(self):
        for name, tree in (("managed", self.embedded), ("checkout", self.checkout)):
            with self.subTest(name=name):
                guards = [n for n in tree.body if isinstance(n, ast.If)
                          and ast.unparse(n.test) == "os.getuid() == 0"
                          and any(isinstance(x, ast.Raise) for x in n.body)]
                self.assertTrue(guards)
                mkdir = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
                         and isinstance(n.func, ast.Attribute) and n.func.attr == "mkdir"]
                self.assertTrue(mkdir)
                self.assertLess(guards[0].lineno, min(mkdir))

    def test_checkout_install_is_separate_from_setup(self):
        options = {n.args[0].value for n in calls(self.setup, "p.add_argument")
                   if n.args and isinstance(n.args[0], ast.Constant)}
        self.assertLessEqual({"--install-cli", "--bin-dir", "--check", "--install"}, options)
        branch = [n for n in self.setup.body if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "a.install_cli"]
        self.assertEqual(len(branch), 1)
        self.assertTrue(calls(branch[0], "p.error"))
        self.assertTrue(any(isinstance(n, ast.Return) and calls(n, "install_cli")
                            for n in branch[0].body))
        self.assertFalse(calls(branch[0], "sp.run"))
        self.assertFalse(calls(self.checkout, "sp.run"))

    def test_negative_controls_for_creation_modes(self):
        # Synthetic syntax only; deliberately no I/O or launcher execution.
        self.assertFalse(managed_exclusive(ast.parse('p.open("w")')))
        self.assertFalse(checkout_exclusive(ast.parse(
            'os.open(p, os.O_CREAT | os.O_WRONLY, 0o755)')))
        self.assertFalse(checkout_exclusive(ast.parse(
            'os.open(p, os.O_CREAT | os.O_WRONLY, 0o755)  # os.O_EXCL')))


if __name__ == "__main__":
    unittest.main()
