"""Local patch to trader-risk/check.py (see .claude/skills/UPSTREAM.md): it fails closed on malformed limits,
blocks non-finite numbers, stale prices and stale batches, and supports max_order_pct."""

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

check = load("trader-risk", "check")

TODAY = "2026-12-09"
NOW = dt.datetime(2026, 12, 9, 21, 45)
PRICES = {"KO": 70.0, "AAPL": 280.0}


def cfg(**over):
    c = {"budget": 3000, "cash_buffer_pct": 3, "max_position_pct": 15, "max_order_usd": 2000,
         "min_order_usd": 5, "max_orders_per_day": 20, "paper": True, "blocked": [],
         "allow_options": False, "allow_margin": False, "allow_short": False}
    c.update(over)
    return c


def buy(sym, usd):
    return {"symbol": sym, "side": "buy", "notional": str(usd), "type": "market", "time_in_force": "day"}


def run(orders, **kw):
    over = kw.pop("cfg", {})
    return check.check(orders, cfg(**over), today=TODAY, now=NOW, **kw)


class FailsClosed(unittest.TestCase):
    def bad(self, **over):
        with self.assertRaises(check.RiskError) as cm:
            run([buy("KO", 100)], cfg=over)
        return str(cm.exception)

    def test_null_or_zero_limits_are_errors_not_no_limit(self):
        self.assertIn("max_order_usd", self.bad(max_order_usd=None))
        self.assertIn("max_order_usd", self.bad(max_order_usd=0))
        self.assertIn("max_orders_per_day", self.bad(max_orders_per_day=0))
        self.assertIn("max_orders_per_day", self.bad(max_orders_per_day=None))
        self.assertIn("max_position_pct", self.bad(max_position_pct=0))
        self.assertIn("max_position_pct", self.bad(max_position_pct=None))

    def test_strings_and_nan_are_errors(self):
        self.assertIn("allow_short", self.bad(allow_short="false"))
        self.assertIn("paper", self.bad(paper="true"))
        self.assertIn("max_position_pct", self.bad(max_position_pct=float("nan")))
        self.assertIn("max_order_usd", self.bad(max_order_usd="2000"))
        self.assertIn("cash_buffer_pct", self.bad(cash_buffer_pct=100))
        self.assertIn("blocked", self.bad(blocked="TSLA"))

    def test_every_problem_is_listed(self):
        msg = self.bad(max_order_usd=0, allow_margin="no")
        self.assertIn("max_order_usd", msg)
        self.assertIn("allow_margin", msg)

    def test_a_valid_config_passes(self):
        self.assertEqual(run([buy("KO", 100)])["pass"], 1)


class NonFinite(unittest.TestCase):
    def test_nan_notional_is_blocked(self):
        res = run([buy("KO", "NaN"), buy("AAPL", 100)])
        self.assertEqual([r["verdict"] for r in res["results"]], ["BLOCK", "PASS"])
        self.assertIn("positive number", " ".join(res["results"][0]["reasons"]))

    def test_infinite_qty_is_blocked(self):
        o = {"symbol": "KO", "side": "buy", "qty": "inf", "type": "market", "time_in_force": "day"}
        res = run([o], prices=PRICES)
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")

    def test_nan_cash_stops_the_check(self):
        with self.assertRaises(check.RiskError):
            run([buy("KO", 100)], portfolio={"cash": "NaN", "positions": []})


class Stale(unittest.TestCase):
    def test_old_prices_block_everything(self):
        res = run([buy("KO", 100)], prices=PRICES, prices_as_of="2026-12-04T21:00:00Z")
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")
        self.assertIn("hours old", " ".join(res["results"][0]["reasons"]))

    def test_fresh_prices_pass(self):
        res = run([buy("KO", 100)], prices=PRICES, prices_as_of="2026-12-09T21:30:00Z")
        self.assertEqual(res["results"][0]["verdict"], "PASS")

    def test_prices_without_a_time_only_warn(self):
        res = run([buy("KO", 100)], prices=PRICES)
        self.assertEqual(res["results"][0]["verdict"], "PASS")
        self.assertTrue(any("as_of" in w for w in res["warnings"]))

    def test_yesterdays_batch_is_blocked(self):
        res = run([buy("KO", 100)], batch_created_at="2026-12-08T22:50:00")
        self.assertIn("stale: this batch was created on 2026-12-08", " ".join(res["results"][0]["reasons"]))
        self.assertEqual(run([buy("KO", 100)], batch_created_at=TODAY + "T14:31:00")["pass"], 1)


class OrderCapPercent(unittest.TestCase):
    def test_max_order_pct_of_the_account(self):
        res = run([buy("KO", 460), buy("AAPL", 440)], cfg={"max_order_pct": 15})  # cap = 15% of $3,000 = $450
        self.assertEqual([r["verdict"] for r in res["results"]], ["BLOCK", "PASS"])
        self.assertIn("$450 max order", " ".join(res["results"][0]["reasons"]))

    def test_the_smaller_cap_wins(self):
        res = run([buy("KO", 300)], cfg={"max_order_pct": 15, "max_order_usd": 250})
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")


class Cli(unittest.TestCase):
    def test_cli_reads_created_at_and_as_of(self):
        with tempfile.TemporaryDirectory() as d:
            orders = os.path.join(d, "orders.json")
            prices = os.path.join(d, "prices.json")
            conf = os.path.join(d, "config.json")
            with open(orders, "w") as fh:
                json.dump({"created_at": "2026-12-09T22:40:00", "orders": [buy("KO", 100)]}, fh)
            with open(prices, "w") as fh:
                json.dump({"as_of": "2026-12-09T21:30:00Z", "prices": PRICES}, fh)
            with open(conf, "w") as fh:
                json.dump(cfg(), fh)
            args = ["--orders", orders, "--config", conf, "--portfolio", os.path.join(d, "none"),
                    "--prices", prices, "--state", os.path.join(d, "none"), "--today", TODAY, "--no-write"]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(args + ["--now", "2026-12-09T21:45:00Z"]), 0)
                self.assertEqual(check.main(args + ["--now", "2026-12-15T21:45:00Z"]), 1)  # prices now too old


if __name__ == "__main__":
    unittest.main()
