"""ISINs from CUSIPs, so every signal names the exact security to search for in Trade Republic.

A US ISIN is "US" + the 9-character CUSIP + one check digit (ISO 6166, Luhn over the letters-as-numbers string).
"""

import re

CUSIP_RE = re.compile(r"^[0-9A-Z*@#]{9}$")


def _value(ch):
    """CUSIP character value: digits as-is, letters A=10..Z=35, then * @ #."""
    if ch.isdigit():
        return int(ch)
    if "A" <= ch <= "Z":
        return ord(ch) - 55
    return {"*": 36, "@": 37, "#": 38}[ch]


def cusip_is_valid(cusip):
    cusip = (cusip or "").strip().upper()
    if not CUSIP_RE.match(cusip) or not cusip[8].isdigit():
        return False
    total = 0
    for i, ch in enumerate(cusip[:8]):
        v = _value(ch)
        if i % 2 == 1:
            v *= 2
        total += v // 10 + v % 10
    return (10 - total % 10) % 10 == int(cusip[8])


def isin_check_digit(body):
    """Check digit for an 11-character ISIN body (country code + national id)."""
    digits = "".join(str(int(c, 36)) for c in body.upper())
    total = 0
    for i, ch in enumerate(reversed(digits)):
        v = int(ch)
        if i % 2 == 0:  # the rightmost digit is doubled, since the check digit goes after it
            v *= 2
        total += v // 10 + v % 10
    return (10 - total % 10) % 10


def isin_from_cusip(cusip, country="US"):
    cusip = (cusip or "").strip().upper()
    if not CUSIP_RE.match(cusip):
        raise ValueError("not a 9-character CUSIP: %r" % cusip)
    body = country.upper() + cusip
    return body + str(isin_check_digit(body))


def isin_is_valid(isin):
    isin = (isin or "").strip().upper()
    if not re.match(r"^[A-Z]{2}[0-9A-Z]{9}[0-9]$", isin):
        return False
    return isin_check_digit(isin[:11]) == int(isin[11])
