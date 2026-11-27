"""NYSE trading calendar plus New York and Berlin time, without a timezone database (works on Python 3.8).

Holidays and 1:00 p.m. early closes follow NYSE's published rules, so no yearly list has to be maintained.
Unscheduled closures (for example a national day of mourning) go into EXTRA_CLOSURES when NYSE announces them.
"""

import datetime as dt

OPEN = dt.time(9, 30)
CLOSE = dt.time(16, 0)
EARLY_CLOSE = dt.time(13, 0)

EXTRA_CLOSURES = {}  # {"YYYY-MM-DD": "reason"}, added by hand when NYSE announces one

# Rebalance days: the first trading day on or after these month-days (about 10 days after the large-company
# 10-K / 10-Q deadlines), the same calendar for paper trading and the backtest.
REBALANCE_ANCHORS = ((3, 10), (5, 20), (8, 20), (11, 20))


# ------------------------------------------------------------------ dates

def nth_weekday(year, month, weekday, n):
    """The n-th `weekday` (Mon=0) of a month; n=-1 is the last one."""
    if n > 0:
        d = dt.date(year, month, 1)
        d += dt.timedelta(days=(weekday - d.weekday()) % 7)
        return d + dt.timedelta(weeks=n - 1)
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def easter(year):
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(year, month, day)


def _observed(d, name):
    """Saturday holidays move to Friday, Sunday holidays to Monday."""
    if d.weekday() == 5:
        return d - dt.timedelta(days=1), name + " (observed)"
    if d.weekday() == 6:
        return d + dt.timedelta(days=1), name + " (observed)"
    return d, name


def holidays(year):
    """{date: name} of full-day NYSE closures in `year`."""
    out = {}
    ny = dt.date(year, 1, 1)
    if ny.weekday() == 6:  # Sunday -> Monday; a Saturday New Year's Day is not observed on the Friday before
        out[ny + dt.timedelta(days=1)] = "New Year's Day (observed)"
    elif ny.weekday() != 5:
        out[ny] = "New Year's Day"
    out[nth_weekday(year, 1, 0, 3)] = "Martin Luther King, Jr. Day"
    out[nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    out[easter(year) - dt.timedelta(days=2)] = "Good Friday"
    out[nth_weekday(year, 5, 0, -1)] = "Memorial Day"
    if year >= 2022:
        d, name = _observed(dt.date(year, 6, 19), "Juneteenth National Independence Day")
        out[d] = name
    d, name = _observed(dt.date(year, 7, 4), "Independence Day")
    out[d] = name
    out[nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    d, name = _observed(dt.date(year, 12, 25), "Christmas Day")
    out[d] = name
    for iso, reason in EXTRA_CLOSURES.items():
        d = dt.date.fromisoformat(iso)
        if d.year == year:
            out[d] = reason
    return out


def early_closes(year):
    """{date: name} of 1:00 p.m. closes: July 3 and Christmas Eve when they fall Monday-Thursday, and the Friday
    after Thanksgiving."""
    out = {}
    for d, name in ((dt.date(year, 7, 3), "day before Independence Day"),
                    (nth_weekday(year, 11, 3, 4) + dt.timedelta(days=1), "day after Thanksgiving"),
                    (dt.date(year, 12, 24), "Christmas Eve")):
        if name != "day after Thanksgiving" and d.weekday() > 3:
            continue
        out[d] = name
    closed = holidays(year)
    return {d: n for d, n in out.items() if d not in closed}


def is_trading_day(d):
    return d.weekday() < 5 and d not in holidays(d.year)


def next_trading_day(d, include_today=False):
    if include_today and is_trading_day(d):
        return d
    d += dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def previous_trading_day(d):
    d -= dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def trading_days_between(start, end):
    """Trading days in (start, end], i.e. how many sessions after `start` up to and including `end`."""
    n, d = 0, start
    while d < end:
        d += dt.timedelta(days=1)
        if is_trading_day(d):
            n += 1
    return n


def session(d):
    """(open, close) New York times for a trading day, or None when the market is closed all day."""
    if not is_trading_day(d):
        return None
    return OPEN, (EARLY_CLOSE if d in early_closes(d.year) else CLOSE)


def rebalance_days(year):
    return [next_trading_day(dt.date(year, m, day), include_today=True) for m, day in REBALANCE_ANCHORS]


def next_rebalance_day(d):
    """The first rebalance day on or after `d`."""
    for year in (d.year, d.year + 1):
        for r in rebalance_days(year):
            if r >= d:
                return r
    raise AssertionError("unreachable")  # pragma: no cover


# ------------------------------------------------------------------ time zones (UTC-naive datetimes in, out)

def _utc(d, hour):
    return dt.datetime.combine(d, dt.time(hour, 0))


def new_york_offset(utc):
    """Hours from UTC in New York: -4 in daylight time (2nd Sunday of March, 2:00, to 1st Sunday of November, 2:00)."""
    start = _utc(nth_weekday(utc.year, 3, 6, 2), 7)   # 2:00 EST = 07:00 UTC
    end = _utc(nth_weekday(utc.year, 11, 6, 1), 6)    # 2:00 EDT = 06:00 UTC
    return -4 if start <= utc.replace(tzinfo=None) < end else -5


def berlin_offset(utc):
    """Hours from UTC in Berlin: +2 in summer time (last Sunday of March to last Sunday of October, 01:00 UTC)."""
    start = _utc(nth_weekday(utc.year, 3, 6, -1), 1)
    end = _utc(nth_weekday(utc.year, 10, 6, -1), 1)
    return 2 if start <= utc.replace(tzinfo=None) < end else 1


def to_new_york(utc):
    utc = utc.replace(tzinfo=None)
    return utc + dt.timedelta(hours=new_york_offset(utc))


def to_berlin(utc):
    utc = utc.replace(tzinfo=None)
    return utc + dt.timedelta(hours=berlin_offset(utc))


def new_york_to_utc(local):
    for off in (-4, -5):
        utc = local - dt.timedelta(hours=off)
        if new_york_offset(utc) == off:
            return utc
    return local + dt.timedelta(hours=5)  # the hour skipped in spring: treat as standard time


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def market_open(utc):
    """True while the regular NYSE session is open at this UTC moment."""
    ny = to_new_york(utc)
    s = session(ny.date())
    return bool(s) and s[0] <= ny.time() < s[1]
