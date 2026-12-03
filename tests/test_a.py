import unittest

from src.a import one


class ATest(unittest.TestCase):
    def test_one(self):
        self.assertEqual(one(), 11)
