import unittest
from scripts.check_stable_paths import stamped


class StablePaths(unittest.TestCase):
    def test_release_in_any_component(self):
        for path in ('example074/module.py', 'docs/guide-v1.2.md',
                     '.github/workflows/setup111.yml', 'tests/test_client_rc2.py',
                     'src/part46_helper.py', 'images/release073.mp4'):
            with self.subTest(path=path):
                self.assertTrue(stamped(path))

    def test_formats_and_platforms(self):
        for path in ('video.mp4', 'dot-sandbox.ps1', 'n8n.json', 'test_e2e.py',
                     'provider/media_input_mp4.py', 'linux-arm64/build.sh'):
            with self.subTest(path=path):
                self.assertFalse(stamped(path))
