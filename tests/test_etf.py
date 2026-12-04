"""The ETF plan: twelve monthly savings-plan instalments into two funds, free of fees, no stop, then hold."""

import datetime as dt
import os
import shutil
import unittest

import _load  # noqa: F401
import test_runner
from scripts import book as bookmod
from scripts import etf, paper_execute, paths, prices, report, track

T = dt.datetime
D = dt.date


class Plan(unittest.TestCase):
    def setUp(self):
        self.e2e = test_runner.EndToEnd("test_first_build_then_fills")
        self.e2e.setUp()
        self.addCleanup(self.e2e.tearDown)

    def test_first_instalment_message_fill_and_no_stop(self):
        _, lg = self.e2e.tick(T(2026, 12, 9, 21, 50))
        buys = lg.find(portfolio="etf")
        self.assertEqual(sorted(s["ticker"] for s in buys), ["CSPX", "VWRA"])
        self.assertTrue(all(s["trigger"] == "savings_plan" and s["stop_price"] is None and not s["conditions"]
                            for s in buys))
        msg = [m for m in self.e2e.tg.sent if m.startswith("[ETF")][0]
        for text in ("instalment 1 of 12", "IE00B5BMR087", "IE00BK5BQT80", "savings plan does this by itself",
                     "no stop and no sell signals"):
            self.assertIn(text, msg)
        self.assertNotIn("SELL IF", msg)
        b = bookmod.Book("etf")
        self.assertAlmostEqual(float(b.pending[0]["notional"]), b.cash / 24, places=1)   # 1/12, half each fund

        _, lg = self.e2e.tick(T(2026, 12, 10, 21, 50))
        b = bookmod.Book("etf")
        self.assertEqual(sorted(b.holdings()), ["CSPX", "VWRA"])
        self.assertTrue(all(s["status"] == "filled" and s["fee_usd"] == 0 for s in lg.find(portfolio="etf")))
        self.assertIsNone(b.meta["CSPX"]["stop_price"])
        self.assertEqual(etf.plan(b), {"done": 1, "last": "2026-12-09"})
        sent = len([m for m in self.e2e.tg.sent if m.startswith("[ETF")])
        self.e2e.tick(T(2026, 12, 11, 21, 50))                                              # same month: nothing
        self.assertEqual(len([m for m in self.e2e.tg.sent if m.startswith("[ETF")]), sent)
        self.assertEqual(len(lg.find(portfolio="etf")), 2)
        self.assertIn("no stop (long-term hold)", report.open_positions({"etf": b}, {"CSPX": 700.0}, 0.92))

    def test_the_schedule(self):
        b = bookmod.Book("etf")
        self.assertTrue(etf.due(b, D(2026, 12, 9)))                                        # the first evening
        etf.mark_done(b, D(2026, 12, 9))
        self.assertFalse(etf.due(b, D(2026, 12, 31)))
        self.assertTrue(etf.due(b, D(2027, 1, 4)))                                         # a new month
        b.pending = [{"symbol": "CSPX"}]
        self.assertFalse(etf.due(b, D(2027, 1, 4)))                                        # last one not filled yet
        b.pending = []
        cash = b.cash
        o = etf.orders(b)
        self.assertEqual([x["symbol"] for x in o], ["CSPX", "VWRA"])
        self.assertAlmostEqual(float(o[0]["notional"]), cash / 11 / 2, places=1)            # the cash left, spread
        self.assertTrue(all(x["savings_plan"] for x in o))
        for m in range(2, 13):
            etf.mark_done(b, D(2027, m, 4))
        self.assertTrue(etf.complete(b))
        self.assertFalse(etf.due(b, D(2028, 1, 3)))                                        # twelve done: hold

    def test_savings_plan_orders_are_free_and_have_no_stop(self):
        cfg = etf.portfolio_config(3000, 2760)
        self.assertIsNone(paper_execute.stop_level(100.0, cfg))
        self.assertEqual(paper_execute.stop_level(100.0, {"stop_loss_pct": 20}), 80.0)
        self.assertEqual(paper_execute.stop_level(100.0, {}), 80.0)
        self.assertIn("etf", paths.PORTFOLIOS)

    def test_london_symbols_keep_their_dot(self):
        self.assertEqual(prices.yahoo_symbol("CSPX.L"), "CSPX.L")
        self.assertEqual(prices.yahoo_symbol("BRK.B"), "BRK-B")

    def test_servers_set_up_before_the_plan_get_the_book(self):
        shutil.rmtree(paths.portfolio_dir("etf"))
        self.assertFalse(etf.exists())
        _, lg = self.e2e.tick(T(2026, 12, 9, 21, 50))
        self.assertTrue(etf.exists())
        b = bookmod.Book("etf")
        self.assertEqual(b.cfg["budget_eur"], bookmod.Book("rules").cfg["budget_eur"])
        self.assertTrue(os.path.isfile(etf.plan_path(b)))
        self.assertEqual(len(track.Ledger().find(portfolio="etf")), 2)


if __name__ == "__main__":
    unittest.main()
