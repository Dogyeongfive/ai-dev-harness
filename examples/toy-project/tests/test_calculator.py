import unittest

from calculator import add


class AddTests(unittest.TestCase):
    def test_positive_numbers(self) -> None:
        self.assertEqual(add(2, 3), 5)

    def test_zero(self) -> None:
        self.assertEqual(add(4, 0), 4)

    def test_negative_numbers(self) -> None:
        self.assertEqual(add(-2, -3), -5)


if __name__ == "__main__":
    unittest.main()
