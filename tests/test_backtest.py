"""The backtest's time machine: nothing from after the simulated moment may reach the runner."""

import datetime as dt
import json
import os
import tempfile
import unittest

import _load  # noqa: F401
import fakes
from backtest import membership, run, summary, timetravel
from scripts import ai_analyst, book as bookmod, config, net, pack, paths, prices, track

D = dt.date
NY = timetravel.ny_to_utc


class FakeHttp:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, ttl=None):
        self.calls.append(url)
        if url not in self.pages:
            raise net.HttpError("404 for %s" % url, 404)
        v = self.pages[url]
        return v if isinstance(v, bytes) else (v if isinstance(v, str) else json.dumps(v)).encode("utf-8")

    def get_text(self, url, ttl=None):
        return self.get(url, ttl).decode("utf-8")

    def get_json(self, url, ttl=None):
        return json.loads(self.get(url, ttl))

    def cache_path(self, url):
        return os.path.join(tempfile.gettempdir(), "nothing-here")


def chart_url(symbol):
    return prices.CHART_URL % (symbol, prices._epoch(timetravel.HISTORY_START),
                               prices._epoch(D(2026, 12, 4)))


def machine(pages):
    return timetravel.TimeTravelWeb(FakeHttp(pages), tempfile.mkdtemp(), D(2026, 12, 3))


DAYS = ["2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09", "2026-07-10"]


class Prices(unittest.TestCase):
    def setUp(self):
        # Yahoo today: a 2:1 split on the 9th, so the earlier closes come split-adjusted (halved)
        closes = {"2026-07-06": 50.0, "2026-07-07": 51.0, "2026-07-08": 52.0, "2026-07-09": 100.0, "2026-07-10": 101.0}
        self.web = machine({chart_url("TA"): fakes.chart(closes, splits=[("2026-07-09", 2)],
                                                          dividends=[("2026-07-07", 0.5)])})

    def bars(self, now):
        self.web.set_now(now)
        return prices.history(self.web, "TA", D(2026, 7, 1), D(2026, 7, 31))

    def test_only_closed_sessions_on_that_days_share_basis(self):
        h = self.bars(NY(D(2026, 7, 8), dt.time(16, 50)))
        self.assertEqual([b["date"] for b in h["bars"]], DAYS[:3])
        self.assertEqual([b["close"] for b in h["bars"]], [100.0, 102.0, 104.0])   # as traded before the split
        self.assertEqual(h["splits"], [])                                           # not known yet
        self.assertEqual(h["dividends"], [("2026-07-07", 1.0)])                     # per pre-split share

    def test_the_morning_sees_yesterday(self):
        h = self.bars(NY(D(2026, 7, 8), dt.time(8, 35)))
        self.assertEqual(h["bars"][-1]["date"], "2026-07-07")

    def test_after_the_split(self):
        h = self.bars(NY(D(2026, 7, 10), dt.time(16, 50)))
        self.assertEqual([b["close"] for b in h["bars"]], [50.0, 51.0, 52.0, 100.0, 101.0])
        self.assertEqual(h["splits"], [("2026-07-09", 2.0)])

    def test_unknown_symbols_and_urls(self):
        self.web.set_now(NY(D(2026, 7, 8), dt.time(16, 50)))
        with self.assertRaises(prices.PriceError):
            prices.history(self.web, "NOPE", D(2026, 7, 1), D(2026, 7, 31))
        with self.assertRaises(net.HttpError):
            self.web.get("https://query1.finance.yahoo.com/v7/finance/quote?symbols=TA")   # a live quote: never
        self.assertEqual(pack.news().parse_rss(self.web.get(pack.news().YAHOO % "TA"), "TA"), [])  # no headlines


class Filings(unittest.TestCase):
    def setUp(self):
        sub = {"name": "TA CORP", "filings": {"recent": {
            "form": ["8-K", "10-Q", "8-K"], "accessionNumber": ["0001-26-3", "0001-26-2", "0001-26-1"],
            "acceptanceDateTime": ["2026-07-09T08:01:00.000Z", "2026-07-08T16:30:00.000Z", "2026-07-07T17:05:00.000Z"],
            "primaryDocument": ["c.htm", "b.htm", "a.htm"], "items": ["2.02,9.01", "", "5.02"]}}}
        idx = "https://www.sec.gov/Archives/edgar/daily-index/2026/QTR3/form.%s.idx"
        self.web = machine({timetravel.SUBMISSIONS_URL % "0000000042": sub,
                            idx % "20260707": "8-K  TA CORP  42  20260707  edgar/data/42/x.txt\n",
                            "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000042.json":
                                {"cik": 42, "entityName": "TA", "facts": {"us-gaap": {
                                    "Revenues": {"units": {"USD": []}}, "SomethingElse": {"units": {}}}}}})
        self.idx = idx

    def test_8k_feed_stops_at_the_simulated_time(self):
        news = pack.news()
        self.web.set_now(NY(D(2026, 7, 8), dt.time(16, 50)))
        items = news.parse_sec_atom(self.web.get(news.SEC_FEED % ("0000000042", "8-K", 10)), "TA")
        self.assertEqual([i["id"] for i in items], ["sec:0001-26-1"])              # not the 10-Q, not the 9th's 8-K
        self.assertEqual(items[0]["items"], ["5.02"])
        self.assertEqual(items[0]["time"].isoformat(), "2026-07-07T21:05:00+00:00")  # 17:05 New York

    def test_filing_documents_only_once_public(self):
        sub = {"filings": {"recent": {"form": ["8-K"], "accessionNumber": ["0000000042-26-000007"],
                                      "acceptanceDateTime": ["2026-07-29T16:05:00.000Z"],
                                      "primaryDocument": ["a.htm"], "items": ["2.02,9.01"]}}}
        doc = "https://www.sec.gov/Archives/edgar/data/42/000000004226000007/ex991.htm"
        web = machine({timetravel.SUBMISSIONS_URL % "0000000042": sub, doc: "<p>Q2 results</p>"})
        web.set_now(NY(D(2026, 7, 29), dt.time(8, 35)))
        with self.assertRaises(net.HttpError):
            web.get(doc)                                                               # filed that afternoon
        web.set_now(NY(D(2026, 7, 29), dt.time(16, 50)))
        self.assertIn(b"Q2 results", web.get(doc))
        with self.assertRaises(net.HttpError):                                         # unknown filing
            web.get(doc.replace("000000004226000007", "000000004226000008"))

    def test_daily_index_only_for_days_that_ended(self):
        self.web.set_now(NY(D(2026, 7, 7), dt.time(16, 50)))
        with self.assertRaises(net.HttpError):
            self.web.get(self.idx % "20260707")
        self.web.set_now(NY(D(2026, 7, 8), dt.time(8, 35)))
        self.assertIn(b"TA CORP", self.web.get(self.idx % "20260707"))

    def test_facts_are_slimmed_and_missing_ones_remembered(self):
        url = "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json"
        doc = self.web.get_json(url % "0000000042")
        self.assertEqual(set(doc["facts"]["us-gaap"]), {"Revenues"})
        calls = len(self.web.http.calls)
        self.web.get_json(url % "0000000042")
        self.assertEqual(len(self.web.http.calls), calls)                             # read from the slim copy
        for _ in range(2):
            with self.assertRaises(net.HttpError):
                self.web.get_json(url % "0000000099")
        self.assertEqual(sum(u == url % "0000000099" for u in self.web.http.calls), 1)


class Members(unittest.TestCase):
    def test_wiki_rows(self):
        text = ("{|\n|-\n! Symbol !! Security !! CIK\n|-\n|{{NyseSymbol|MMM}}\n|[[3M]]|| x || 0000066740\n"
                "|-\n|\t{{NasdaqSymbol|FB}}\t||\t[[Facebook]] || || 0001326801\n|-\n| {{NyseSymbol|XX}} || no cik\n")
        self.assertEqual(membership.parse_wiki(text), {"MMM": "0000066740", "FB": "0001326801"})

    def test_universe_on_a_date(self):
        m = membership.Membership.__new__(membership.Membership)
        m.history = [("2013-01-02", ["FB", "OLD", "REUSED", "AAPL"]), ("2026-06-30", ["META", "AAPL"])]
        m.snapshots = [("2014-01-01", {"FB": "0001326801", "OLD": "0000000007", "REUSED": "0000000008"})]
        m.current = {"META": "0001326801", "AAPL": "0000320193", "REUSED": "0000000999"}
        m.by_cik = {v: k for k, v in m.current.items()}
        m._sub = {c: {"name": "N", "sic": "3571"} for c in ("0001326801", "0000000007", "0000000008", "0000320193")}
        rows, meta = m.universe(D(2013, 6, 3))
        by = {r["listed_as"]: r for r in rows}
        self.assertEqual((by["FB"]["ticker"], by["FB"]["yahoo"]), ("META", "META"))   # renamed: today's ticker
        self.assertEqual(by["OLD"]["yahoo"], "OLD")                                    # gone: its old symbol
        self.assertNotIn("REUSED", by)                                                 # the symbol is someone else's now
        self.assertEqual(meta["members"], 4)
        self.assertEqual(meta["no_longer_listed"], ["OLD", "REUSED"])


class Patience(unittest.TestCase):
    def test_waits_out_limits_but_not_other_errors(self):
        answers = [ai_analyst.AIError("Claude Code exited 1: usage limit reached"), ({"ok": True}, {})]

        class Inner:
            def ask(self, *a):
                x = answers.pop(0)
                if isinstance(x, Exception):
                    raise x
                return x

        slept = []
        c = run.PatientClient(Inner(), lambda m: None, wait=60, sleep=slept.append)
        self.assertEqual(c.ask("s", "b", {})[0], {"ok": True})
        self.assertEqual(slept, [60])
        answers.append(ai_analyst.AIError("answer does not match the schema"))
        with self.assertRaises(ai_analyst.AIError):
            c.ask("s", "b", {})


class PaidOut(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp()
        self.saved = (paths.TRADER, paths.JOURNAL)
        paths.use_root(os.path.join(root, "trader"), os.path.join(root, "journal"))
        self.addCleanup(paths.use_root, *self.saved)

    def test_a_holding_without_prices_is_sold_at_its_last_close(self):
        cfg = config.portfolio_config(1000, 900)
        b = bookmod.Book.create("rules", cfg)
        b.portfolio = {"cash": 0.0, "positions": [{"ticker": "GONE", "shares": 10.0,
                                                   "lots": [{"date": "2026-06-01", "shares": 10.0, "cost": 400.0}]}]}
        b.meta = {"GONE": {"entry_date": "2026-06-01", "entry_price": 40.0, "signal_id": "S-0001"}}
        b.save()
        closes = {d: 40.0 for d in ["2026-06-0%d" % i for i in range(1, 6)]}
        fx = {d: 1.1 for d in ["2026-07-%02d" % i for i in range(1, 32)]
              if dt.date.fromisoformat(d).weekday() < 5}
        web = machine({chart_url("GONE"): fakes.chart(closes), chart_url("EURUSD=X"): fakes.chart(fx)})
        web.set_now(NY(D(2026, 7, 2), dt.time(16, 50)))
        ledger = track.Ledger()
        done = run.settle_delisted({"rules": bookmod.Book("rules")}, D(2026, 7, 2), web, ledger, {}, lambda m: None)
        self.assertEqual(done, ["rules GONE"])
        after = bookmod.Book("rules")
        self.assertEqual(after.holdings(), {})
        self.assertAlmostEqual(after.cash, 400.0 - 1.1, places=2)                      # last close, minus EUR 1 ($1.10)
        sell = [s for s in ledger.find() if s["trigger"] == "delisted"][0]
        self.assertEqual((sell["status"], sell["closes"]), ("filled", "S-0001"))


class Verdict(unittest.TestCase):
    def test_stats_windows_and_checks(self):
        pts = [("2020-01-02", 100.0), ("2021-12-31", 150.0), ("2022-06-30", 90.0), ("2024-01-02", 180.0)]
        s = summary.stats(pts)
        self.assertEqual((s["total_pct"], s["max_drawdown_pct"]), (80.0, 40.0))
        self.assertEqual(summary.window(pts, "2021-12-31", "2024-01-02")[0], ("2021-12-31", 150.0))
        self.assertEqual(summary.align(pts, {"2020-01-01": 1.0, "2022-01-03": 2.0})[1], ("2021-12-31", 1.0))
        periods = {"in_sample": {"portfolio": {"cagr_pct": 9.0}, "RSP": {"cagr_pct": 8.0}},
                   "full": {"portfolio": {"cagr_pct": 7.0, "max_drawdown_pct": 40.0}, "SPY": {"cagr_pct": 9.0}}}
        self.assertEqual([c["pass"] for c in summary.checks(periods)], [True, None, False, None, False])


if __name__ == "__main__":
    unittest.main()
