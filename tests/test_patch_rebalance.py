"""Local patches to trader-rebalance/rebalance.py and trader-screener/screen.py (see .claude/skills/UPSTREAM.md)."""

import unittest

from _load import load

rebalance = load("trader-rebalance", "rebalance")
screen = load("trader-screener", "screen")
check = load("trader-risk", "check")

CFG = {"cash_buffer_pct": 3, "max_position_pct": 15, "max_order_usd": 2000, "min_order_usd": 110,
       "max_orders_per_day": 20, "rebalance_band_pct": 5, "fractional": True, "paper": True}


def portfolio(**shares):
    return {"cash": 50.0, "positions": [{"ticker": t, "shares": n, "lots": [{"date": "2026-12-10", "shares": n,
                                                                               "cost": 100.0}]}
                                        for t, n in shares.items()]}


class SellAll(unittest.TestCase):
    def test_full_exit_never_rounds_up_and_passes_the_risk_check(self):
        pf = portfolio(KO=3.66285)                       # 4-place rounding would ask for 3.6629 shares
        prices = {"KO": 70.0, "AAPL": 280.0}
        res = rebalance.plan(pf, prices, {"AAPL": 100.0}, CFG, sell_untracked=True)
        sell = [o for o in res["orders"] if o["side"] == "sell"][0]
        self.assertEqual(sell["qty"], "3.66285")
        self.assertTrue(sell["sell_all"])
        verdict = check.check([sell], dict(CFG, budget=1000), portfolio=pf, prices=prices,
                              today="2026-12-10")["results"][0]
        self.assertEqual(verdict["verdict"], "PASS", verdict["reasons"])

    def test_tiny_leftovers_are_still_sold(self):
        pf = portfolio(KO=0.25)                          # $17.50, under the $110 minimum order
        res = rebalance.plan(pf, {"KO": 70.0, "AAPL": 280.0}, {"AAPL": 100.0}, CFG, sell_untracked=True)
        self.assertTrue(any(o["side"] == "sell" and o["symbol"] == "KO" for o in res["orders"]))

    def test_floor_qty(self):
        self.assertEqual(rebalance.floor_qty(3.6628599999), 3.662859)  # 6 places, always down
        self.assertEqual(rebalance.floor_qty(3.66285), 3.66285)         # float noise doesn't drop a share-millionth
        self.assertEqual(rebalance.fmt_qty_exact(2.0), "2")


class OrderCapPercent(unittest.TestCase):
    def test_buys_are_cut_to_max_order_pct(self):
        pf = {"cash": 3000.0, "positions": []}
        cfg = dict(CFG, max_order_pct=10, max_position_pct=100)
        res = rebalance.plan(pf, {"KO": 70.0}, {"KO": 100.0}, cfg)
        buy = res["orders"][0]
        self.assertEqual(buy["notional"], "300")       # 10% of the $3,000 account, not $2,000
        self.assertTrue(any("max order" in n for n in res["notes"]))


class ScreenPricesDict(unittest.TestCase):
    def test_add_prices_accepts_a_dict(self):
        rows = [{"ticker": "KO", "eps_ttm": 2.8}]
        as_of = screen.add_prices(rows, {"as_of": "2026-12-09", "prices": {"KO": 70.0}})
        self.assertEqual(as_of, "2026-12-09")
        self.assertEqual(rows[0]["pe"], 25.0)
        rows = [{"ticker": "KO", "eps_ttm": 2.8}]
        screen.add_prices(rows, {"KO": 56.0})
        self.assertEqual(rows[0]["pe"], 20.0)


if __name__ == "__main__":
    unittest.main()
