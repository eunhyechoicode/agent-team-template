import unittest

from src.a import three


class ThreeTest(unittest.TestCase):
    def test_three(self):
        self.assertEqual(three(), 33)
