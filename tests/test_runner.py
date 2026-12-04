"""End to end on fake SEC and Yahoo data: first build, fills, no double runs, catching up a missed day."""

import datetime as dt
import io
import os
import subprocess
import sys
import tempfile
import unittest
import weakref

import _load
import fakes
from scripts import book as bookmod
from scripts import config, notify_telegram, nyse_calendar, paths, runner, screen_run, track, universe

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
        charts["CSPX.L"] = fakes.chart({d: 700.0 for d in days})           # the ETF plan's two funds
        charts["VWRA.L"] = fakes.chart({d: 150.0 for d in days})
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
        self.assertEqual(len(self.tg.sent), 3)                           # RULES stays silent; RULES+AI, AI PICKS, ETF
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
        res, _ = self.tick(T(2026, 12, 9, 20, 0))                        # 15:00 New York, the first run ever
        self.assertEqual(res, {})                                        # waits for today's close, not yesterday's
        res, lg = self.tick(T(2026, 12, 9, 21, 50))                      # 16:50
        self.assertEqual(list(res), ["evening"])
        self.assertEqual(runner.load_state()["done"]["evening"], "2026-12-09")

    def test_a_first_run_on_a_weekend_does_the_last_trading_day(self):
        res, _ = self.tick(T(2026, 12, 12, 15, 0))                       # Saturday
        self.assertEqual(list(res), ["evening"])
        self.assertEqual(runner.load_state()["done"]["evening"], "2026-12-11")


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


class ScreenMemory(unittest.TestCase):
    """The server is small and shared: holding every company's SEC facts (about 20 MB each parsed) once took it
    down. The screen may hold one company's facts at a time."""

    def test_one_companys_facts_at_a_time(self):
        e2e = EndToEnd("test_first_build_then_fills")
        e2e.setUp()
        self.addCleanup(e2e.tearDown)

        class Doc(dict):  # a dict that can be watched with a weak reference
            pass

        class Watching(fakes.FakeWeb):
            def __init__(self, *args):
                fakes.FakeWeb.__init__(self, *args)
                self.docs, self.alive_max = [], 0

            def get_json(self, url, ttl=None):
                doc = fakes.FakeWeb.get_json(self, url, ttl)
                if "companyfacts/CIK" not in url:
                    return doc
                self.docs = [r for r in self.docs if r() is not None]
                self.alive_max = max(self.alive_max, len(self.docs))   # earlier documents still in memory
                doc = Doc(doc)
                self.docs.append(weakref.ref(doc))
                return doc

        web = Watching(e2e.web.facts, e2e.web.charts)
        res = screen_run.run(web, universe.load(), config.load_rules(), dt.date(2026, 12, 9))
        self.assertEqual(web.alive_max, 0, "earlier companies' SEC facts were still in memory")
        self.assertEqual(len(res["ranked"]), 10)
        self.assertGreater(sum("companyfacts" in u for u in web.calls), len(COMPANIES))   # pass 2 reads again


class GoodNeighbour(unittest.TestCase):
    """Each check runs in a child process, so the settings don't stick to the test run."""

    def child(self, code):
        out = subprocess.run([sys.executable, "-c", "import sys\nsys.path.insert(0, %r)\n%s" % (_load.REPO, code)],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.split()

    def linux_only(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("the kernel enforces these on Linux only")
        if runner.MEMORY_LIMIT_MB <= 0:
            self.skipTest("memory cap switched off with TRADER_MEMORY_LIMIT_MB")

    def test_low_priority_first_to_go_and_capped(self):
        nice, oom, soft = self.child(
            "import os, resource\nfrom scripts import runner\nrunner.be_a_good_neighbour()\nprint(os.nice(0))\n"
            "p = '/proc/self/oom_score_adj'\nprint(open(p).read().strip() if os.path.exists(p) else 'none')\n"
            "print(resource.getrlimit(resource.RLIMIT_AS)[0])")
        self.assertGreaterEqual(int(nice), 10)
        self.linux_only()
        self.assertEqual(oom, "1000")
        self.assertEqual(int(soft), runner.MEMORY_LIMIT_MB * 1024 * 1024)

    def test_a_runaway_allocation_fails_instead_of_eating_the_server(self):
        self.linux_only()
        (result,) = self.child(
            "from scripts import runner\nrunner.be_a_good_neighbour()\ntry:\n"
            "    b = bytearray(%d * 1048576)\n    print('allocated')\nexcept MemoryError:\n    print('refused')"
            % (runner.MEMORY_LIMIT_MB + 64))
        self.assertEqual(result, "refused")

    def test_claude_code_runs_without_the_cap(self):
        self.linux_only()
        soft, hard = self.child(
            "import subprocess, sys\nfrom scripts import ai_analyst, runner\nrunner.be_a_good_neighbour()\n"
            "code = 'import resource; print(*resource.getrlimit(resource.RLIMIT_AS))'\n"
            "print(subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,\n"
            "                     preexec_fn=ai_analyst._lift_memory_limit).stdout)")
        self.assertEqual(soft, hard)

    def test_lifting_never_raises(self):
        from scripts import ai_analyst
        ai_analyst._lift_memory_limit()   # on macOS setrlimit(RLIMIT_AS) raises ValueError; this must not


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
