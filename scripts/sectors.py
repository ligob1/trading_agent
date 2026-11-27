"""Sector from an SEC SIC code, for the "max 3 names per sector" rule.

SIC's ten top-level divisions are too coarse (Apple and Pfizer are both "manufacturing"), so this maps 2-digit major
groups, with a few 4-digit exceptions, to eleven GICS-like sectors. Exact GICS agreement doesn't matter here: the
rule only has to stop a portfolio from piling into one industry.
"""

SECTORS = ("Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials",
           "Health Care", "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities")

# (first SIC, last SIC, sector), checked before the 2-digit table
EXCEPTIONS = (
    (2833, 2836, "Health Care"),            # drugs
    (2840, 2844, "Consumer Staples"),       # soap, detergents, cosmetics
    (3570, 3579, "Information Technology"),  # computers and office machines
    (3630, 3639, "Consumer Discretionary"),  # household appliances
    (3710, 3716, "Consumer Discretionary"),  # motor vehicles and parts
    (3840, 3859, "Health Care"),            # medical instruments and supplies
    (5122, 5122, "Health Care"),            # drug wholesale
    (5331, 5331, "Consumer Staples"),       # variety stores
    (5399, 5399, "Consumer Staples"),       # general merchandise (warehouse clubs)
    (5400, 5499, "Consumer Staples"),       # food stores
    (5912, 5912, "Consumer Staples"),       # drug stores
    (6500, 6599, "Real Estate"),
    (6798, 6798, "Real Estate"),            # REITs
    (7370, 7379, "Information Technology"),  # software and computer services
)

MAJOR = {}
for lo, hi, sector in (
        (1, 9, "Consumer Staples"), (10, 10, "Materials"), (12, 13, "Energy"), (14, 14, "Materials"),
        (15, 17, "Industrials"), (20, 21, "Consumer Staples"), (22, 23, "Consumer Discretionary"),
        (24, 26, "Materials"), (27, 27, "Communication Services"), (28, 28, "Materials"), (29, 29, "Energy"),
        (30, 30, "Materials"), (31, 31, "Consumer Discretionary"), (32, 33, "Materials"), (34, 35, "Industrials"),
        (36, 36, "Information Technology"), (37, 37, "Industrials"), (38, 38, "Information Technology"),
        (39, 39, "Consumer Discretionary"), (40, 47, "Industrials"), (48, 48, "Communication Services"),
        (49, 49, "Utilities"), (50, 50, "Industrials"), (51, 51, "Consumer Staples"),
        (52, 59, "Consumer Discretionary"), (60, 67, "Financials"), (70, 72, "Consumer Discretionary"),
        (73, 73, "Industrials"), (75, 76, "Consumer Discretionary"), (78, 78, "Communication Services"),
        (79, 79, "Consumer Discretionary"), (80, 80, "Health Care"), (82, 83, "Consumer Discretionary"),
        (87, 87, "Industrials"), (89, 89, "Industrials")):
    for g in range(lo, hi + 1):
        MAJOR[g] = sector


def sector_for(sic):
    """Sector name for a SIC code (int or str); "Other" when unknown."""
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return "Other"
    for lo, hi, sector in EXCEPTIONS:
        if lo <= code <= hi:
            return sector
    return MAJOR.get(code // 100, "Other")
