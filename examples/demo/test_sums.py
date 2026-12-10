import unittest

from sums import total


class SumTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total(3, 5), 8)