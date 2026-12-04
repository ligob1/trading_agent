import datetime as dt
import os
import tempfile
import unittest

import _load  # noqa: F401
from scripts import book as bookmod
from scripts import config, paper_execute, rules, track

D = dt.date.fromisoformat
RATE = 0.92  # euros per dollar


def bar(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c, "adjclose": c, "volume": 1}


def new_book(cash=3000.0):
    folder = os.path.join(tempfile.mkdtemp(), "rules")
    cfg = config.portfolio_config(cash, cash * RATE)
    return bookmod.Book.create("rules", cfg, folder)


def ledger():
    return track.Ledger(os.path.join(tempfile.mkdtemp(), "signals.db"))


class Ledger(unittest.TestCase):
    def test_ids_updates_and_json_fields(self):
        lg = ledger()
        a = lg.add(action="BUY", portfolio="rules", ticker="KO", conditions=["stop 56"], status="pending")
        b = lg.add(action="SELL_ALL", portfolio="rules", ticker="KO", closes=a)
        self.assertEqual((a, b), ("S-0001", "S-0002"))
        lg.record_fill(a, "2026-12-10", 70.07, 4.0, 1.09)
        got = lg.get("s-0001")
        self.assertEqual((got["status"], got["fill_price"], got["conditions"]), ("filled", 70.07, ["stop 56"]))
        self.assertEqual([s["id"] for s in lg.find(ticker="KO", action="BUY")], ["S-0001"])
        self.assertEqual(lg.last(1)[0]["id"], "S-0002")

    def test_rejects_unknown_actions_and_fields(self):
        lg = ledger()
        with self.assertRaises(ValueError):
            lg.add(action="SHORT", ticker="KO")
        with self.assertRaises(ValueError):
            lg.add(action="BUY", ticker="KO", leverage=10)

    def test_ids_survive_reopening(self):
        path = os.path.join(tempfile.mkdtemp(), "signals.db")
        track.Ledger(path).add(action="BUY", ticker="KO")
        self.assertEqual(track.Ledger(path).add(action="BUY", ticker="KO"), "S-0002")


class FillDay(unittest.TestCase):
    def test_before_and_after_the_close(self):
        self.assertEqual(paper_execute.fill_day(dt.datetime(2026, 12, 9, 13, 30)), D("2026-12-09"))  # 08:30 NY
        self.assertEqual(paper_execute.fill_day(dt.datetime(2026, 12, 9, 21, 45)), D("2026-12-10"))  # 16:45 NY
        self.assertEqual(paper_execute.fill_day(dt.datetime(2026, 12, 11, 21, 45)), D("2026-12-14"))  # Fri -> Mon
        self.assertEqual(paper_execute.fill_day(dt.datetime(2026, 11, 25, 21, 45)), D("2026-11-27"))  # Thanksgiving


class Execute(unittest.TestCase):
    def setUp(self):
        self.b = new_book()
        self.lg = ledger()

    def pend(self, **o):
        sid = self.lg.add(action="BUY" if o["side"] == "buy" else "SELL_ALL", portfolio="rules",
                          ticker=o["symbol"], status="pending")
        o["signal_id"] = sid
        self.b.pending.append(o)
        return sid

    def test_buy_at_the_close_with_slippage_and_fee(self):
        sid = self.pend(symbol="KO", side="buy", notional="290", fill_on="2026-12-10")
        ev = paper_execute.execute_due(self.b, {"KO": {"2026-12-10": bar(99, 101, 98, 100.0)}}, RATE,
                                       D("2026-12-10"), self.lg)
        self.assertEqual(ev[0]["kind"], "fill")
        self.assertAlmostEqual(ev[0]["price"], 100.1)                  # 10 bps slippage
        qty = self.b.holdings()["KO"]
        self.assertAlmostEqual(qty, 2.897102)                          # floor of 290 / 100.1
        fee = round(1 / RATE, 4)
        self.assertAlmostEqual(self.b.cash, round(3000 - round(qty * 100.1, 2) - fee, 2), places=2)
        self.assertAlmostEqual(self.b.meta["KO"]["stop_price"], round(100.1 * 0.8, 4), places=3)
        self.assertEqual(self.lg.get(sid)["status"], "filled")
        self.assertEqual(self.b.pending, [])

    def test_not_due_yet_and_missing_prices(self):
        self.pend(symbol="KO", side="buy", notional="290", fill_on="2026-12-11")
        sid = self.pend(symbol="PEP", side="buy", notional="290", fill_on="2026-12-01")
        ev = paper_execute.execute_due(self.b, {}, RATE, D("2026-12-10"), self.lg)
        self.assertEqual([e["kind"] for e in ev], ["skipped"])          # PEP: no price for 7 trading days
        self.assertEqual(self.lg.get(sid)["status"], "skipped")
        self.assertEqual([o["symbol"] for o in self.b.pending], ["KO"])  # KO waits for its day

    def test_sell_all_sells_everything(self):
        self.pend(symbol="KO", side="buy", notional="290", fill_on="2026-12-10")
        paper_execute.execute_due(self.b, {"KO": {"2026-12-10": bar(99, 101, 98, 100.0)}}, RATE, D("2026-12-10"),
                                  self.lg)
        self.pend(symbol="KO", side="sell", qty="1", sell_all=True, fill_on="2026-12-11")
        paper_execute.execute_due(self.b, {"KO": {"2026-12-11": bar(100, 101, 99, 100.0)}}, RATE, D("2026-12-11"),
                                  self.lg)
        self.assertEqual(self.b.holdings(), {})
        self.assertNotIn("KO", self.b.meta)


class Stops(unittest.TestCase):
    def setUp(self):
        self.b = new_book()
        self.lg = ledger()
        sid = self.lg.add(action="BUY", ticker="KO", status="pending")
        self.b.pending.append({"symbol": "KO", "side": "buy", "notional": "290", "fill_on": "2026-12-10",
                               "signal_id": sid})
        paper_execute.execute_due(self.b, {"KO": {"2026-12-10": bar(99, 101, 98, 100.0)}}, RATE, D("2026-12-10"),
                                  self.lg)
        self.stop = self.b.meta["KO"]["stop_price"]

    def test_stop_fills_at_the_stop(self):
        ev = paper_execute.check_stops(self.b, {"KO": {"2026-12-14": bar(90, 91, 79, 85)}}, D("2026-12-14"), RATE,
                                       self.lg, "2026-12-14T21:45:00Z")
        self.assertEqual((ev[0]["kind"], ev[0]["price"], ev[0]["gap"]), ("stop", self.stop, False))
        self.assertEqual(self.b.holdings(), {})
        sig = self.lg.get(ev[0]["signal_id"])
        self.assertEqual((sig["trigger"], sig["status"], sig["closes"]), ("stop", "filled", "S-0001"))

    def test_gap_fills_at_the_open(self):
        ev = paper_execute.check_stops(self.b, {"KO": {"2026-12-14": bar(70, 72, 69, 71)}}, D("2026-12-14"), RATE,
                                       self.lg, "2026-12-14T21:45:00Z")
        self.assertEqual((ev[0]["price"], ev[0]["gap"]), (70, True))

    def test_no_stop_above_the_level(self):
        ev = paper_execute.check_stops(self.b, {"KO": {"2026-12-14": bar(99, 101, 81, 100)}}, D("2026-12-14"), RATE,
                                       self.lg, "2026-12-14T21:45:00Z")
        self.assertEqual(ev, [])

    def test_a_bad_tick_low_does_not_trigger_the_stop(self):
        ev = paper_execute.check_stops(self.b, {"KO": {"2026-12-14": bar(99, 101, 1.0, 98)}}, D("2026-12-14"), RATE,
                                       self.lg, "2026-12-14T21:45:00Z")              # Yahoo: low $1, close $98
        self.assertEqual(ev, [])
        self.assertEqual(paper_execute.day_low(bar(99, 101, 1.0, 98)), 98)
        self.assertEqual(paper_execute.day_low(bar(99, 101, 60, 98)), 60)            # a real fall of 40% counts


class Dividends(unittest.TestCase):
    def test_only_ex_dates_after_entry_are_credited(self):
        b = new_book()
        lg = ledger()
        sid = lg.add(action="BUY", ticker="KO", status="pending")
        b.pending.append({"symbol": "KO", "side": "buy", "notional": "300", "fill_on": "2026-12-10", "signal_id": sid})
        paper_execute.execute_due(b, {"KO": {"2026-12-10": bar(99, 101, 98, 100.0)}}, RATE, D("2026-12-10"), lg)
        cash = b.cash
        got = paper_execute.credit_dividends(b, {"KO": [("2026-12-10", 0.5), ("2026-12-12", 0.5)]}, D("2026-12-14"))
        shares = b.holdings()["KO"]
        self.assertEqual(got, [("KO", "2026-12-12", round(shares * 0.5 * 0.85, 2))])
        self.assertAlmostEqual(b.cash, cash + got[0][2], places=2)
        self.assertEqual(paper_execute.credit_dividends(b, {"KO": [("2026-12-12", 0.5)]}, D("2026-12-15")), [])


class Rules(unittest.TestCase):
    # letters only: the pack's risk check rejects anything that doesn't look like a US ticker
    INFO = {"T" + chr(65 + i): {"cik": "C%d" % i, "sector": "S%d" % (i % 6)} for i in range(12)}

    def test_first_build_gives_ten_equal_buys_that_pass_the_risk_check(self):
        b = new_book(3240.0)
        ranked = sorted(self.INFO)
        prices = {t: 50.0 + i for i, t in enumerate(ranked)}
        orders, chosen, notes = rules.rebalance(b, ranked, self.INFO, prices)
        self.assertEqual(len(chosen), 10)
        self.assertEqual({o["side"] for o in orders}, {"buy"})
        self.assertEqual({o["notional"] for o in orders}, {"314"})      # 9.7% of $3,240, whole dollars
        now = dt.datetime(2026, 12, 9, 21, 50)
        passed, blocked, _ = rules.risk_check(b, orders, prices, "2026-12-09T21:45:00Z", now)
        self.assertEqual((len(passed), blocked), (10, []))

    def test_rebalance_waits_for_pending_fills(self):
        b = new_book()
        b.pending.append({"symbol": "KO", "side": "buy", "notional": "300", "fill_on": "2026-12-10", "signal_id": "x"})
        orders, _, notes = rules.rebalance(b, ["KO"], {}, {"KO": 70.0})
        self.assertEqual(orders, [])
        self.assertIn("postponed", notes[0])

    def test_valuation_exit(self):
        b = new_book()
        lg = ledger()
        sid = lg.add(action="BUY", ticker="KO", status="pending")
        b.pending.append({"symbol": "KO", "side": "buy", "notional": "300", "fill_on": "2026-12-10", "signal_id": sid})
        paper_execute.execute_due(b, {"KO": {"2026-12-10": bar(99, 101, 98, 100.0)}}, RATE, D("2026-12-10"), lg)
        self.assertEqual(rules.valuation_exits(b, {"KO": 4.0}, {"KO": 100.0}), [])          # P/E 25
        out = rules.valuation_exits(b, {"KO": 3.0}, {"KO": 100.0})                          # P/E 33.3
        self.assertTrue(out[0]["sell_all"])
        self.assertIn("P/E 33.3", out[0]["why"])

    def test_risk_check_blocks_an_oversized_order(self):
        b = new_book(3000.0)
        o = {"symbol": "KO", "side": "buy", "notional": "600", "type": "market", "time_in_force": "day"}
        passed, blocked, _ = rules.risk_check(b, [o], {"KO": 70.0}, "2026-12-09T21:45:00Z",
                                              dt.datetime(2026, 12, 9, 21, 50))
        self.assertEqual(passed, [])
        self.assertIn("max order", " ".join(blocked[0][1]))             # 15% of $3,000 = $450


if __name__ == "__main__":
    unittest.main()
