"""Negative controls for release documentation, with no working-tree edits."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_install_docs as docs


class TestDocs(unittest.TestCase):
    def test_current_guides(self):
        for path, text in [('docs/setup015.md', ''), ('docs/setup.md', 'cd dot-sandbox-v0.1.0'),
                           ('docs/setup.md', '# Dot Sandbox pre-release'),
                           ('docs/setup.md', '# Dot Provider candidate'),
                           ('docs/setup.md', '[Mac](macos-notes.md)'), ('CLAUDE.md', 'README.md')]:
            with self.subTest(path=path, text=text), self.assertRaises(ValueError):
                docs.current_guide(path, text, '1.0.0')
        docs.current_guide('docs/compatibility.md', 'cd dot-sandbox-v0.1.0', '1.0.0')

    def test_reject_drift(self):
        cases = [
            ('AGENTS.md', 'For 0.0.1 use this version', 'version pin'),
            ('README.md', 'git clone --branch v0.0.1 example', 'stale release'),
            ('CLAUDE.md', '[file](missing-guide.md)', 'missing'),
            ('README.md', '[section](#made-up-heading)', 'unknown #'),
            ('README.md', './dot-sandbox provider imaginary', 'unknown CLI'),
            ('README.md', './dot-sandbox autopilot imaginary', 'unknown CLI'),
        ]
        for name, suffix, reason in cases:
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, reason):
                docs.check(overrides={name: (docs.ROOT/name).read_text() + '\n' + suffix})

    def test_reject_platform_drift(self):
        name = 'docs/agent-install.md'
        changed = (docs.ROOT/name).read_text().replace('| Windows | Preview |', '| Windows | Managed |')
        with self.assertRaisesRegex(ValueError, 'Windows'):
            docs.check(overrides={name: changed})


if __name__ == '__main__':
    unittest.main()
