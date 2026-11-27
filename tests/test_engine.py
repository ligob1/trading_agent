import datetime as dt
import json
import os
import unittest

import tempfile

import fakes
from _load import FIX
from scripts import config, engine, paths, prices, targets

D = dt.date.fromisoformat


def apple():
    with open(os.path.join(FIX, "trader-analyst", "companyfacts-CIK0000320193.json")) as fh:
        return json.load(fh)


def fact(start, end, val, filed, fp):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": "10-Q", "fy": 2026, "fp": fp,
            "accn": "0000000000-26-%s" % filed.replace("-", "")}


QUARTERS = [("2025-04-01", "2025-06-30", "2025-07-30", "Q3"), ("2025-07-01", "2025-09-30", "2025-10-30", "Q4"),
            ("2025-10-01", "2025-12-31", "2026-01-30", "Q1"), ("2026-01-01", "2026-03-31", "2026-04-30", "Q2")]


def splitter():
    """A company with four quarters filed before a 10:1 split on 2026-06-10, then a post-split 10-Q on 2026-08-01
    that reports the new quarter and restates the prior one on the new share basis."""
    rev, ni, oi, eps = [], [], [], []
    for start, end, filed, fp in QUARTERS:
        rev.append(fact(start, end, 100.0, filed, fp))
        ni.append(fact(start, end, 20.0, filed, fp))
        oi.append(fact(start, end, 25.0, filed, fp))
        eps.append(fact(start, end, 2.0, filed, fp))       # pre-split basis
    new = ("2026-04-01", "2026-06-30", "2026-08-01", "Q3")
    rev.append(fact(new[0], new[1], 100.0, new[2], new[3]))
    ni.append(fact(new[0], new[1], 20.0, new[2], new[3]))
    oi.append(fact(new[0], new[1], 25.0, new[2], new[3]))
    eps.append(fact(new[0], new[1], 0.2, new[2], new[3]))   # post-split basis
    eps.append(fact("2026-01-01", "2026-03-31", 0.2, "2026-08-01", "Q3"))  # prior quarter restated
    unit = lambda rows: {"units": {"USD": rows}}
    return {"cik": 1, "entityName": "Splitter Inc", "facts": {"us-gaap": {
        "Revenues": unit(rev), "NetIncomeLoss": unit(ni), "OperatingIncomeLoss": unit(oi),
        "EarningsPerShareDiluted": {"units": {"USD/shares": eps}}}}}


SPLITS = [("2026-06-10", 10.0)]


class PointInTime(unittest.TestCase):
    def test_a_filing_is_unknown_until_the_day_after_it_is_filed(self):
        before = engine.metrics(apple(), D("2026-07-31"), "AAPL")
        after = engine.metrics(apple(), D("2026-08-01"), "AAPL")
        self.assertEqual(before["period_end"], "2026-03-28")
        self.assertEqual(after["period_end"], "2026-06-27")
        self.assertEqual(after["eps_ttm"], 8.71)             # the pack's own expected number

    def test_matches_the_pack_when_everything_is_known(self):
        row = engine.metrics(apple(), D("2026-10-13"), "AAPL", price=341.27)
        self.assertEqual(row["revenue_growth_yoy"], 16.4)
        self.assertEqual(row["pe"], 39.2)                    # same P/E the screener fixture shows
        self.assertEqual(row["data_age_days"], (D("2026-10-13") - D("2026-06-27")).days)

    def test_no_facts_yet_gives_none(self):
        self.assertIsNone(engine.metrics(apple(), D("2020-01-01"), "AAPL"))


class Splits(unittest.TestCase):
    def test_between_the_split_and_the_restating_filing(self):
        row = engine.metrics(splitter(), D("2026-07-01"), "SPLT", splits=SPLITS, price=20.0)
        self.assertEqual(row["eps_ttm"], 0.8)                # 4 x 2.0 / 10, on today's share basis
        self.assertEqual(row["pe"], 25.0)                    # not 2.5
        naive = engine.metrics(splitter(), D("2026-07-01"), "SPLT", price=20.0)
        self.assertEqual(naive["pe"], 2.5)                   # the bug this guards against

    def test_after_the_restating_filing(self):
        row = engine.metrics(splitter(), D("2026-08-02"), "SPLT", splits=SPLITS, price=20.0)
        self.assertEqual(row["eps_ttm"], 0.8)
        self.assertEqual(row["pe"], 25.0)

    def test_split_factor(self):
        self.assertEqual(engine.split_factor_after([("2024-06-10", 10.0), ("2021-07-20", 4.0)], "2021-01-01"), 40.0)
        self.assertEqual(engine.split_factor_after([("2024-06-10", 10.0)], "2024-06-10"), 1.0)

    def test_derived_metrics(self):
        row = engine.metrics(splitter(), D("2026-08-02"), "SPLT", splits=SPLITS)
        self.assertEqual(row["net_minus_operating_margin"], -5.0)  # 20% net vs 25% operating


class OneOffs(unittest.TestCase):
    """Rules v2: net income may not exceed operating income over the four quarters the P/E uses."""

    def company(self, gain_quarter=None, gain=0.0):
        cf = fakes.company_facts("0000000042", "Gains Corp", 5.0, 20.0, 15.0, 1.0)   # 20% operating, 15% net
        if gain_quarter is not None:
            cf["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"][gain_quarter]["val"] += gain
        return cf

    def test_a_gain_two_quarters_back_fails_the_twelve_month_check(self):
        row = engine.metrics(self.company(gain_quarter=5, gain=900.0), D("2026-12-01"), "GAIN")   # Q1 2026
        self.assertLessEqual(row["net_minus_operating_margin"], 0)           # the latest quarter looks clean
        self.assertGreater(row["net_minus_operating_margin_ttm"], 0)         # the twelve months don't

    def test_no_gain_passes(self):
        row = engine.metrics(self.company(), D("2026-12-01"), "CLEAN")
        self.assertEqual(row["net_minus_operating_margin_ttm"], -5.0)

    def test_operating_income_above_revenue_in_one_quarter(self):
        cf = self.company()
        cf["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]["USD"][7]["val"] = 1200.0   # Q3 2026, revenue 1050
        row = engine.metrics(cf, D("2026-12-01"), "SOLD")
        self.assertGreater(row["max_operating_margin_4q"], 100)
        self.assertEqual(engine.metrics(self.company(), D("2026-12-01"), "PLAIN")["max_operating_margin_4q"], 20.0)

    def test_a_missing_quarter_gives_none(self):
        cf = self.company()
        for concept in ("Revenues", "OperatingIncomeLoss", "NetIncomeLoss"):
            del cf["facts"]["us-gaap"][concept]["units"]["USD"][6]              # Q2 2026 never filed
        row = engine.metrics(cf, D("2026-12-01"), "GAPPY")
        self.assertIsNone(row["net_minus_operating_margin_ttm"])
        self.assertIsNone(row["max_operating_margin_4q"])


class RulesFile(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(paths, k) for k in ("TRADER", "JOURNAL", "CACHE", "BRIEFINGS", "LOGS", "STATE")}
        root = tempfile.mkdtemp()
        paths.use_root(os.path.join(root, "trader"), os.path.join(root, "journal"))

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(paths, k, v)

    def test_an_older_version_on_disk_is_replaced(self):
        old = dict(config.RULES_SPEC, version=1, rules=[{"metric": "eps_ttm", "op": ">", "value": 0}])
        config.write_json(config.rules_path(), old)
        config.load_rules()
        self.assertEqual(config.read_json(config.rules_path())["version"], config.RULES_SPEC["version"])
        self.assertIn("net_minus_operating_margin_ttm",
                      [r["metric"] for r in config.read_json(config.rules_path())["rules"]])

    def test_the_current_version_is_left_alone(self):
        same = dict(config.RULES_SPEC, top=15)
        config.write_json(config.rules_path(), same)
        config.load_rules()
        self.assertEqual(config.read_json(config.rules_path())["top"], 15)


class Targets(unittest.TestCase):
    INFO = {"GOOGL": {"cik": "G", "sector": "Tech"}, "GOOG": {"cik": "G", "sector": "Tech"},
            "AAA": {"cik": "A", "sector": "Tech"}, "BBB": {"cik": "B", "sector": "Tech"},
            "CCC": {"cik": "C", "sector": "Tech"}, "DDD": {"cik": "D", "sector": "Energy"},
            "EEE": {"cik": "E", "sector": "Energy"}}

    def test_one_class_per_company_and_sector_cap(self):
        chosen, notes = targets.choose(["GOOGL", "GOOG", "AAA", "BBB", "CCC", "DDD"], [], self.INFO, top_n=10)
        self.assertEqual(chosen, ["GOOGL", "AAA", "BBB", "DDD"])   # GOOG same company; CCC is a 4th Tech name
        self.assertTrue(any("only 4 of 10" in n for n in notes))

    def test_a_held_class_is_preferred(self):
        chosen, _ = targets.choose(["GOOGL", "GOOG", "DDD"], ["GOOG"], self.INFO, top_n=2)
        self.assertEqual(chosen, ["GOOG", "DDD"])

    def test_hold_buffer(self):
        ranked = ["T%02d" % i for i in range(30)]
        info = {t: {"cik": t, "sector": "S%d" % (i % 10)} for i, t in enumerate(ranked)}
        chosen, _ = targets.choose(ranked, ["T15", "T25"], info, top_n=10, keep_rank=20, max_per_sector=3)
        self.assertIn("T15", chosen)                        # held, still in the top 20: kept
        self.assertNotIn("T25", chosen)                     # held but ranked 26th: replaced
        self.assertEqual(len(chosen), 10)

    def test_slot_cap(self):
        self.assertAlmostEqual(targets.slot_cap_pct(3, 10), 9.7)


class Chart(unittest.TestCase):
    PAYLOAD = {"chart": {"result": [{
        "meta": {"currency": "USD"},
        "timestamp": [1765290600, 1765377000, 1765463400],   # 2025-12-09/10/11 14:30 UTC
        "events": {"splits": {"1765377000": {"date": 1765377000, "numerator": 4, "denominator": 1}},
                   "dividends": {"1765463400": {"date": 1765463400, "amount": 0.25}}},
        "indicators": {"quote": [{"open": [10, 11, None], "high": [11, 12, 13], "low": [9, 10, 11],
                                  "close": [10.5, None, 12.5], "volume": [100, 200, 300]}],
                       "adjclose": [{"adjclose": [10.4, None, 12.5]}]}}], "error": None}}

    def test_parse_chart(self):
        h = prices.parse_chart(self.PAYLOAD, "KO")
        self.assertEqual([b["date"] for b in h["bars"]], ["2025-12-09", "2025-12-11"])  # null close skipped
        self.assertEqual(h["bars"][1]["open"], 12.5)        # missing open falls back to the close
        self.assertEqual(h["splits"], [("2025-12-10", 4.0)])
        self.assertEqual(h["dividends"], [("2025-12-11", 0.25)])

    def test_unknown_ticker(self):
        with self.assertRaises(prices.PriceError):
            prices.parse_chart({"chart": {"result": None, "error": {"description": "No data found"}}}, "ZZZZ")

    def test_yahoo_symbol(self):
        self.assertEqual(prices.yahoo_symbol("brk.b"), "BRK-B")


class FakeWeb:
    def __init__(self, answers):
        self.answers = answers

    def get_text(self, url, ttl=None):
        for key, value in self.answers.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(url)


class Quotes(unittest.TestCase):
    def test_stooq_fallback(self):
        from scripts import net
        web = FakeWeb({"finance.yahoo.com": net.HttpError("blocked", 429),
                       "stooq.com": "Symbol,Date,Time,Open,High,Low,Close,Volume\nKO.US,2026-12-09,22:00:00,70,71,69,70.5,1"})
        q = prices.quote(web, "KO")
        self.assertEqual((q["price"], q["source"]), (70.5, "stooq"))

    def test_no_price_anywhere(self):
        from scripts import net
        web = FakeWeb({"finance.yahoo.com": net.HttpError("blocked", 429), "stooq.com": net.HttpError("404", 404)})
        with self.assertRaises(prices.PriceError):
            prices.quote(web, "KO")


if __name__ == "__main__":
    unittest.main()
