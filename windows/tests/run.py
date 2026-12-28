"""Run the Windows suite with files owned by the current user, as in a normal session.

An elevated administrator creates files owned by the Administrators group, and the
private-directory check refuses those. CI runners are always elevated.
"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from windows.win_os import own_new_files


if __name__ == '__main__':
    own_new_files()
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
