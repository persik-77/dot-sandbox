"""Only inert installer fixtures: no shell or real launcher operations."""
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_distribution_install as launcher


class CacheDirectory(unittest.TestCase):
    def test_unsafe_cache_cannot_be_populated_after_preview(self):
        fixture = launcher.PrivateLauncher()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        cache = launcher.ROOT / "autopilot" / "verification" / "__pycache__"
        fixture.dirs.add(cache)
        fixture.files[cache / "other.pyc"] = b"inert"
        fixture.run_plan()  # A private directory with unrelated data is fine.
        for uid, mode in ((1234, 0o770), (1234, 0o1777), (4321, 0o700)):
            with self.subTest(uid=uid, mode=mode):
                def info(fd):
                    result = fixture.info(fd)
                    if fd == cache:
                        result.st_uid = uid
                        result.st_mode = stat.S_IFDIR | mode
                    return result

                fixture.os.fstat = info
                fixture.run_plan(code=1)
        self.assertEqual(fixture.mutations, [])


if __name__ == "__main__":
    unittest.main()
