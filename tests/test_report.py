"""Track record: splits in paper books, values, trade outcomes, scoreboard, bot commands, CSV export."""

import csv
import datetime as dt
import os
import tempfile
import unittest

import _load  # noqa: F401
import test_paper
import test_runner
from scripts import book as bookmod, paper_execute, paths, report, runner, track

D = dt.date.fromisoformat
T = dt.datetime


class Splits(unittest.TestCase):
    def test_a_split_adjusts_shares_entry_and_stop_once(self):
        b = test_paper.new_book()
        lg = test_paper.ledger()
        sid = lg.add(action="BUY", ticker="KO", status="pending")
        b.pending.append({"symbol": "KO", "side": "buy", "notional": "300", "fill_on": "2026-12-10", "signal_id": sid})
        paper_execute.execute_due(b, {"KO": {"2026-12-10": test_paper.bar(99, 101, 98, 100.0)}}, 0.92,
                                  D("2026-12-10"), lg)
        shares, entry, stop = b.holdings()["KO"], b.meta["KO"]["entry_price"], b.meta["KO"]["stop_price"]
        done = paper_execute.apply_splits(b, {"KO": [("2026-12-14", 2.0), ("2026-01-05", 3.0)]}, D("2026-12-15"))
        self.assertEqual(done, [("KO", "2026-12-14", 2.0)])                 # the old split predates the position
        self.assertAlmostEqual(b.holdings()["KO"], round(shares * 2, 6))
        self.assertAlmostEqual(b.meta["KO"]["entry_price"], round(entry / 2, 4))
        self.assertAlmostEqual(b.meta["KO"]["stop_price"], round(stop / 2, 4))
        self.assertEqual(paper_execute.apply_splits(b, {"KO": [("2026-12-14", 2.0)]}, D("2026-12-16")), [])


class Track(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp()
        self.saved = {k: getattr(paths, k) for k in ("TRADER", "JOURNAL", "CACHE", "BRIEFINGS", "LOGS", "STATE")}
        paths.use_root(os.path.join(root, "trader"), os.path.join(root, "journal"))
        self.lg = track.Ledger()
        self.prices = {("KO", "2026-12-10"): 100.0, ("KO", "2026-12-20"): 110.0, ("KO", None): 110.0,
                       ("SPY", "2026-12-10"): 600.0, ("SPY", "2026-12-20"): 606.0, ("SPY", None): 612.0,
                       ("PEP", None): 90.0}

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(paths, k, v)

    def price_on(self, t, iso):
        return self.prices.get((t, iso))

    def trade(self, closed=True):
        buy = self.lg.add(action="BUY", portfolio="rules", ticker="KO", status="pending", trigger="first_build")
        self.lg.record_fill(buy, "2026-12-10", 100.1, 3.0, 1.09)
        if closed:
            sell = self.lg.add(action="SELL_ALL", portfolio="rules", ticker="KO", status="pending", closes=buy,
                               reasons="P/E 31 is above 30")
            self.lg.record_fill(sell, "2026-12-20", 109.9, 3.0, 1.09)
        return buy

    def test_closed_trade_outcome_after_costs_vs_the_sp500(self):
        self.trade()
        o = report.buy_outcomes(self.lg, self.price_on)[0]
        self.assertFalse(o["open"])
        costs = 100 * (2 * 1.09) / (100.1 * 3.0) + 0.2
        self.assertAlmostEqual(o["return_pct"], 10.0 - costs, places=3)
        self.assertAlmostEqual(o["spy_pct"], 1.0)
        self.assertEqual(o["exit_reason"], "P/E 31 is above 30")

    def test_open_trade_uses_todays_price(self):
        self.trade(closed=False)
        o = report.buy_outcomes(self.lg, self.price_on)[0]
        self.assertTrue(o["open"])
        self.assertAlmostEqual(o["spy_pct"], 2.0)

    def test_sell_follow_through_and_veto_shadow(self):
        self.trade()
        after = {5: 104.5, 20: 99.0}
        moves = report.sell_follow_through(self.lg, lambda t, d, n: after.get(n))
        self.assertAlmostEqual(moves[0][1][5], 100 * (104.5 / 109.9 - 1))
        self.assertNotIn(60, moves[0][1])                                    # not that far yet
        self.lg.add(action="VETO", portfolio="rules_ai", ticker="PEP", price_at_signal=100.0, status="shadow")
        vetoed, approved, n = report.veto_shadow(self.lg, self.price_on, [])
        self.assertEqual((round(vetoed, 1), approved, n), (-10.0, None, 1))

    def test_values_and_scoreboard(self):
        books = {}
        for n in paths.PORTFOLIOS:
            books[n] = bookmod.Book.create(n, dict(test_paper.config.portfolio_config(3000, 2760)))
        report.record_values(D("2026-12-10"), books, {"SPY": 600.0}, 0.92)
        report.record_values(D("2026-12-11"), books, {"SPY": 612.0}, 0.92)
        report.record_values(D("2026-12-11"), books, {"SPY": 612.0}, 0.92)   # a re-run replaces, not duplicates
        self.assertEqual(len(report.read_values()), 2 * len(paths.PORTFOLIOS))
        r = report.portfolio_returns()["rules"]
        self.assertAlmostEqual(r["spy_pct"], 2.0)
        self.assertAlmostEqual(r["excess_pts"], -2.0)                      # all cash vs a rising market
        self.trade()
        text = report.scoreboard(self.lg, self.price_on, D("2026-12-11"))
        self.assertIn("<pre>", text)
        self.assertIn("too few to judge (1/30)", text)
        self.assertIn("S&amp;P 500 since the start: +2.0%", text)

    def test_commands(self):
        buy = self.trade(closed=False)
        books = {n: bookmod.Book.create(n, test_paper.config.portfolio_config(3000, 2760)) for n in paths.PORTFOLIOS}
        args = (self.lg, books, {"KO": 110.0}, 0.92, self.price_on, D("2026-12-11"))
        self.assertEqual(report.answer("/report", *args)[1], "HTML")
        self.assertEqual(report.answer("/open", *args)[0], "No open positions.")
        detail = report.answer("/signal %s" % buy.lower(), *args)[0]
        self.assertIn("#%s RULES BUY KO" % buy, detail)
        self.assertIn("(still open)", detail)
        self.assertIn(buy, report.answer("/last", *args)[0])
        self.assertIn("/report", report.answer("hello", *args)[0])
        self.assertEqual(report.answer("/signal S-9999", *args)[0], "No signal S-9999.")

    def test_only_your_chat_gets_answers(self):
        class Tg:
            chat_id = "42"
            sent = []

            def get_updates(self, offset=None):
                return [{"update_id": 7, "message": {"chat": {"id": 99}, "text": "/report"}},
                        {"update_id": 8, "message": {"chat": {"id": 42}, "text": "/help"}}]

            def send_message(self, text, parse_mode=None):
                self.sent.append(text)

        class Deps:
            telegram, ledger = Tg(), self.lg
        state = {}
        n = report.handle_commands(Deps, state, lambda: ({}, {}, 0.92, self.price_on), D("2026-12-11"))
        self.assertEqual(n, 1)
        self.assertEqual(state["bot_offset"], 9)
        self.assertIn("/signal", Tg.sent[0])

    def test_csv_export(self):
        self.trade()
        path = report.export_csv(self.lg, os.path.join(paths.JOURNAL, "exports", "x.csv"))
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([r["action"] for r in rows], ["BUY", "SELL_ALL"])


class RunnerReports(unittest.TestCase):
    def test_values_recorded_every_evening(self):
        e2e = test_runner.EndToEnd("test_first_build_then_fills")
        e2e.setUp()
        self.addCleanup(e2e.tearDown)
        runner.tick(runner.Deps(e2e.web, e2e.tg, track.Ledger(), T(2026, 12, 9, 21, 50)))
        runner.tick(runner.Deps(e2e.web, e2e.tg, track.Ledger(), T(2026, 12, 10, 21, 50)))
        dates = sorted({r["date"] for r in report.read_values()})
        self.assertEqual(dates, ["2026-12-09", "2026-12-10"])


if __name__ == "__main__":
    unittest.main()
