"""Optional native YAML path. The default venv may only support JSON syntax."""
import importlib.util
from pathlib import Path
import unittest
from clients071_profiles import edit, MODEL


@unittest.skipUnless(importlib.util.find_spec('yaml'), 'optional PyYAML not installed')
class NativeYaml(unittest.TestCase):
    def test_roundtrip(self):
        for name,raw in [('hermes',b'model: mine\n# keep this comment\n'),
                         ('hermes',b'model: mine\nproviders: {}\n'),
                         ('hermes',b'model: mine'),
                         ('hermes',b'providers:\n    existing:\n        name: Existing\nmodel: mine\n'),
                         ('continue',b'schema: v1\nmodels:\n  - name: First\n    model: one\n')]:
            record = dict(client=name+'-'+'e'*24,port=18861)
            path = Path('config.yaml')
            out = edit(raw,path,record,[MODEL])
            self.assertIn(b'dot-auto',out)
            self.assertEqual(edit(out,path,record,[MODEL],True),raw)

    def test_reject_ambiguous_yaml(self):
        for raw in (b'a: 1\na: 2\n',b'a: &anchor [1]\nb: *anchor\n',b'providers: []\n'):
            with self.assertRaises(ValueError):
                edit(raw,Path('config.yaml'),dict(client='hermes-'+'d'*24,port=18861),[MODEL])
