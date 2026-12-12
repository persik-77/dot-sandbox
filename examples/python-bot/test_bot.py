from unittest import TestCase
from bot import reply


class Bot(TestCase):
    def test_double(self):
        self.assertEqual(reply("/double 21"),"42")

    def test_bad_input(self):
        self.assertTrue(reply("/double no").startswith("Usage"))
