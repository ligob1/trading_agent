import unittest

import _load  # noqa: F401  (puts the repo on sys.path)
from scripts import isin


class Isin(unittest.TestCase):
    KNOWN = {"037833100": "US0378331005",   # Apple
             "594918104": "US5949181045",   # Microsoft
             "02079K305": "US02079K3059",   # Alphabet class A (letter in the CUSIP)
             "084670702": "US0846707026"}   # Berkshire Hathaway class B

    def test_known_isins(self):
        for cusip, expected in self.KNOWN.items():
            self.assertEqual(isin.isin_from_cusip(cusip), expected, cusip)
            self.assertTrue(isin.isin_is_valid(expected), expected)
            self.assertTrue(isin.cusip_is_valid(cusip), cusip)

    def test_bad_input(self):
        self.assertFalse(isin.cusip_is_valid("037833101"))  # wrong check digit
        self.assertFalse(isin.isin_is_valid("US0378331004"))
        with self.assertRaises(ValueError):
            isin.isin_from_cusip("12345")

    def test_lowercase_and_spaces(self):
        self.assertEqual(isin.isin_from_cusip(" 02079k305 "), "US02079K3059")


if __name__ == "__main__":
    unittest.main()
