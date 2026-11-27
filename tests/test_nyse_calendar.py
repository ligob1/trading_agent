import datetime as dt
import unittest

from _load import load
from scripts import nyse_calendar as cal

alerts = load("trader-alerts", "alerts")
D = dt.date.fromisoformat


class Holidays(unittest.TestCase):
    def test_2026_and_2027_match_nyse_published_lists(self):
        for year in (2026, 2027):
            mine = {d.isoformat() for d in cal.holidays(year)}
            published = {k for k in alerts.NYSE_HOLIDAYS if k.startswith(str(year))}
            self.assertEqual(mine, published, year)

    def test_early_closes_match_published_lists(self):
        for year in (2026, 2027):
            mine = {d.isoformat() for d in cal.early_closes(year)}
            published = {k for k in alerts.NYSE_EARLY_CLOSE if k.startswith(str(year))}
            self.assertEqual(mine, published, year)

    def test_2028_follows_the_rules(self):
        h = {d.isoformat(): n for d, n in cal.holidays(2028).items()}
        self.assertNotIn("2027-12-31", h)              # Saturday New Year's Day is not observed on Friday
        self.assertEqual(h["2028-04-14"], "Good Friday")  # Easter 2028 is April 16
        self.assertIn("2028-07-04", h)
        self.assertEqual(len(h), 9)
        self.assertEqual({d.isoformat() for d in cal.early_closes(2028)}, {"2028-07-03", "2028-11-24"})

    def test_easter(self):
        self.assertEqual(cal.easter(2026), D("2026-04-05"))
        self.assertEqual(cal.easter(2027), D("2027-03-28"))
        self.assertEqual(cal.easter(2028), D("2028-04-16"))

    def test_extra_closures(self):
        cal.EXTRA_CLOSURES["2026-12-28"] = "unscheduled closure"
        try:
            self.assertFalse(cal.is_trading_day(D("2026-12-28")))
        finally:
            del cal.EXTRA_CLOSURES["2026-12-28"]
        self.assertTrue(cal.is_trading_day(D("2026-12-28")))


class TradingDays(unittest.TestCase):
    def test_weekends_and_holidays(self):
        self.assertFalse(cal.is_trading_day(D("2026-11-26")))  # Thanksgiving
        self.assertTrue(cal.is_trading_day(D("2026-11-27")))   # early close, still open
        self.assertFalse(cal.is_trading_day(D("2026-11-28")))  # Saturday

    def test_next_and_previous(self):
        self.assertEqual(cal.next_trading_day(D("2026-11-25")), D("2026-11-27"))
        self.assertEqual(cal.previous_trading_day(D("2026-11-30")), D("2026-11-27"))
        self.assertEqual(cal.next_trading_day(D("2026-11-27"), include_today=True), D("2026-11-27"))

    def test_trading_days_between(self):
        self.assertEqual(cal.trading_days_between(D("2026-11-25"), D("2026-11-30")), 2)  # Fri 27, Mon 30

    def test_sessions(self):
        self.assertEqual(cal.session(D("2026-11-27")), (dt.time(9, 30), dt.time(13, 0)))
        self.assertEqual(cal.session(D("2026-11-30")), (dt.time(9, 30), dt.time(16, 0)))
        self.assertIsNone(cal.session(D("2026-11-26")))

    def test_rebalance_days(self):
        self.assertEqual([d.isoformat() for d in cal.rebalance_days(2027)],
                         ["2027-03-10", "2027-05-20", "2027-08-20", "2027-11-22"])  # Nov 20 is a Saturday
        self.assertEqual(cal.next_rebalance_day(D("2026-11-27")), D("2027-03-10"))
        self.assertEqual(cal.next_rebalance_day(D("2027-03-10")), D("2027-03-10"))


class Clocks(unittest.TestCase):
    def test_new_york_offset_matches_the_pack(self):
        t = dt.datetime(2026, 1, 1, 0, 0)
        while t.year < 2028:
            self.assertEqual(cal.new_york_offset(t), alerts.eastern_offset(t), t)
            t += dt.timedelta(hours=7)

    def test_berlin_summer_time(self):
        self.assertEqual(cal.berlin_offset(dt.datetime(2026, 3, 29, 0, 59)), 1)
        self.assertEqual(cal.berlin_offset(dt.datetime(2026, 3, 29, 1, 0)), 2)
        self.assertEqual(cal.berlin_offset(dt.datetime(2026, 10, 25, 0, 59)), 2)
        self.assertEqual(cal.berlin_offset(dt.datetime(2026, 10, 25, 1, 0)), 1)

    def test_conversions(self):
        utc = dt.datetime(2026, 12, 9, 13, 30)                 # winter: New York -5, Berlin +1
        self.assertEqual(cal.to_new_york(utc), dt.datetime(2026, 12, 9, 8, 30))
        self.assertEqual(cal.to_berlin(utc), dt.datetime(2026, 12, 9, 14, 30))
        self.assertEqual(cal.new_york_to_utc(dt.datetime(2027, 7, 1, 16, 45)), dt.datetime(2027, 7, 1, 20, 45))

    def test_market_open(self):
        self.assertTrue(cal.market_open(dt.datetime(2026, 12, 9, 15, 0)))    # 10:00 New York
        self.assertFalse(cal.market_open(dt.datetime(2026, 12, 9, 21, 0)))   # 16:00, closed
        self.assertFalse(cal.market_open(dt.datetime(2026, 11, 27, 18, 30)))  # 13:30 on an early-close day


if __name__ == "__main__":
    unittest.main()
