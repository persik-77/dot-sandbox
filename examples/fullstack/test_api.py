from unittest import TestCase
from api import double


class Api(TestCase):
    def test_response(self):
        self.assertEqual(double("n=21"),{"answer":42})

    def test_invalid(self):
        with self.assertRaises(ValueError):
            double("n=-2")
