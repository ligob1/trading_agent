"""End to end on fake SEC and Yahoo data: first build, fills, no double runs, catching up a missed day."""

import datetime as dt
import io
import os
import tempfile
import unittest

import _load  # noqa: F401
import fakes
from scripts import book as bookmod
from scripts import notify_telegram, nyse_calendar, paths, runner, track, universe

T = dt.datetime
SAVED = {k: getattr(paths, k) for k in ("TRADER", "JOURNAL", "CACHE", "BRIEFINGS", "LOGS", "STATE")}

# 10 companies that pass every rule, one too expensive (P/E 40), one with a thin margin (10%)
COMPANIES = [("T" + chr(65 + i), 20.0 + i, 10.0 + i) for i in range(10)] + [("TK", 25.0, 40.0), ("TL", 10.0, 15.0)]


def trading_days(start, end):
    d, out = start, []
    while d <= end:
        if nyse_calendar.is_trading_day(d):
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


class EndToEnd(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp()
        paths.use_root(os.path.join(root, "trader"), os.path.join(root, "journal"))
        days = trading_days(dt.date(2026, 11, 2), dt.date(2026, 12, 31))
        facts, charts, rows = {}, {}, []
        for i, (t, margin, pe) in enumerate(COMPANIES):
            cik = "%010d" % (1000 + i)
            facts[cik] = fakes.company_facts(cik, "%s Corp" % t, 5.0, margin, 10.0, 1.0)
            charts[t] = fakes.chart({d: pe * 4.0 for d in days})          # TTM EPS 4.0, so P/E = pe
            rows.append({"ticker": t, "yahoo": t, "name": "%s CORP" % t, "cusip": "037833100", "isin": "US0378331005",
                         "cik": cik, "sic": "3571", "sector": "Sector %d" % (i % 6), "spy_weight": 1.0})
        charts["SPY"] = fakes.chart({d: 600.0 for d in days})
        charts["EURUSD=X"] = fakes.chart({d: 1.0 / 0.92 for d in days})   # 0.92 euros per dollar
        universe.write(rows, {"stocks": len(rows)}, paths.TRADER)
        self.web = fakes.FakeWeb(facts, charts)
        self.out = io.StringIO()
        self.tg = notify_telegram.DryRun(self.out)
        runner.init(3000, 0.92)

    def tearDown(self):
        for k, v in SAVED.items():
            setattr(paths, k, v)

    def tick(self, now):
        lg = track.Ledger()
        try:
            return runner.tick(runner.Deps(self.web, self.tg, lg, now)), lg
        finally:
            pass

    def test_first_build_then_fills(self):
        res, lg = self.tick(T(2026, 12, 9, 21, 50))                      # Wednesday, 16:50 New York
        self.assertEqual(list(res), ["evening"])
        buys = lg.find(action="BUY")
        self.assertEqual(len([s for s in buys if s["portfolio"] == "rules"]), 10)
        self.assertEqual(len([s for s in buys if s["portfolio"] == "rules_ai"]), 10)
        self.assertNotIn("TK", {s["ticker"] for s in buys})              # P/E 40
        self.assertNotIn("TL", {s["ticker"] for s in buys})              # 10% margin
        self.assertEqual(len(self.tg.sent), 2)                           # RULES stays silent
        msg = [m for m in self.tg.sent if m.startswith("[RULES+AI")][0]
        self.assertIn("SELL IF: price below", msg)
        self.assertIn("set this as a stop order in Trade Republic", msg)
        self.assertIn("AI step not active yet", msg)
        self.assertTrue(all(s["message_ids"] for s in lg.find(portfolio="rules_ai")))
        self.assertTrue(all(s["status"] == "pending" for s in buys))

        res, lg = self.tick(T(2026, 12, 10, 21, 50))                     # next evening: fills at today's close
        b = bookmod.Book("rules")
        self.assertEqual(len(b.holdings()), 10)
        self.assertEqual(b.pending, [])
        self.assertTrue(all(s["status"] == "filled" and s["fill_date"] == "2026-12-10" for s in lg.find(action="BUY")))
        self.assertGreater(b.cash, 0)
        self.assertLess(b.cash, 0.1 * b.cfg["budget"])                   # ~3% buffer plus rounding
        self.assertIn("Paper fills", self.tg.sent[-2] + self.tg.sent[-1])

        sent = len(self.tg.sent)
        res, _ = self.tick(T(2026, 12, 10, 22, 5))                       # same evening again: nothing to do
        self.assertEqual(res, {})
        self.assertEqual(len(self.tg.sent), sent)

    def test_a_missed_day_is_caught_up(self):
        self.tick(T(2026, 12, 9, 21, 50))
        self.tick(T(2026, 12, 10, 21, 50))
        res, _ = self.tick(T(2026, 12, 14, 21, 50))                     # Monday; Friday the 11th was missed
        self.assertEqual(len(res["evening"]), 2)
        friday = [m for m in self.tg.sent if "11 Dec 2026" in m]
        self.assertTrue(any("catching up" in m for m in friday))
        self.assertTrue(any(m.startswith("<b>Scoreboard, 11 Dec 2026") for m in friday))   # the week's last session
        self.assertEqual(runner.load_state()["done"]["evening"], "2026-12-14")

    def test_nothing_runs_before_the_evening_window(self):
        res, _ = self.tick(T(2026, 12, 9, 20, 0))                        # 15:00 New York: market still open
        self.assertEqual(list(res), ["evening"])                         # first run ever does the last finished day
        res, _ = self.tick(T(2026, 12, 9, 20, 10))
        self.assertEqual(res, {})


class DryRun(unittest.TestCase):
    def test_scratch_copy_leaves_the_real_data_alone(self):
        e2e = EndToEnd("test_first_build_then_fills")
        e2e.setUp()
        self.addCleanup(e2e.tearDown)
        real = {k: getattr(paths, k) for k in SAVED}
        real_state = runner.state_path()
        tmp = runner.use_scratch_copy()
        try:
            self.assertTrue(paths.TRADER.startswith(tmp))
            self.assertEqual(paths.CACHE, real["CACHE"])                                # downloads stay shared
            self.assertTrue(os.path.isfile(os.path.join(paths.TRADER, "universe.csv")))   # data was copied
            runner.tick(runner.Deps(e2e.web, e2e.tg, track.Ledger(), T(2026, 12, 9, 21, 50)))
            self.assertTrue(runner.load_state()["first_build"]["rules"])               # done in the copy
        finally:
            for k, v in real.items():
                setattr(paths, k, v)
        self.assertEqual(runner.state_path(), real_state)
        self.assertFalse(runner.load_state()["first_build"]["rules"])                 # the real data is untouched
        self.assertEqual(track.Ledger().find(), [])


class Windows(unittest.TestCase):
    def test_evening_days_due(self):
        st = {"done": {"evening": "2026-12-09"}}
        self.assertEqual(runner.evening_days_due(T(2026, 12, 10, 21, 0), st), [])      # 16:00 New York: too early
        self.assertEqual(runner.evening_days_due(T(2026, 12, 10, 21, 50), st), [dt.date(2026, 12, 10)])
        st = {"done": {"evening": "2026-11-30"}}
        self.assertEqual(len(runner.evening_days_due(T(2026, 12, 14, 21, 50), st)), runner.MAX_CATCH_UP)

    def test_morning_due(self):
        self.assertEqual(runner.morning_due(T(2026, 12, 9, 13, 35), {"done": {}}), dt.date(2026, 12, 9))  # 08:35
        self.assertIsNone(runner.morning_due(T(2026, 12, 9, 14, 35), {"done": {}}))                       # 09:35
        self.assertIsNone(runner.morning_due(T(2026, 12, 12, 13, 35), {"done": {}}))                      # Saturday


if __name__ == "__main__":
    unittest.main()
