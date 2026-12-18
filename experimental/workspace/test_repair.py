"""Exercise revision policy without making network or browser requests."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet
import repair


class Correction(unittest.TestCase):
    def run_case(self, answers, expected_status):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        fleet.init(db)
        repair.submit(db, 'trial', 'first', 'recompute', '42', 2)
        sent = []

        def reply(slot, task, prompt):
            if prompt is None:
                return None
            self.assertNotIn(task, sent)
            self.assertNotIn('42', prompt)
            sent.append(task)
            return answers[len(sent) - 1]

        for _ in range(5):
            fleet.tick(db, reply, lambda slot: True)
        self.assertEqual(len(sent), len(answers))
        self.assertEqual(db.execute('SELECT status FROM correction').fetchone()[0], expected_status)

    def test_corrected(self):
        self.run_case(['41', '42'], 'accepted')

    def test_budget(self):
        self.run_case(['41', '40', '39'], 'exhausted')

    def test_unknown_is_not_retried(self):
        self.run_case([None], 'active')


if __name__ == '__main__':
    unittest.main()
