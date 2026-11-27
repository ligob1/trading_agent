"""The news alarm: triggers, one alert per event, the AI caps, and the market-hours window."""

import datetime as dt
import unittest

import _load  # noqa: F401
import fakes
import test_ai
import test_runner
from scripts import alarm, ai_analyst, book as bookmod, runner, track, universe

T = dt.datetime


class Alarm(unittest.TestCase):
    def setUp(self):
        self.e2e = test_runner.EndToEnd("test_first_build_then_fills")
        self.e2e.setUp()
        self.addCleanup(self.e2e.tearDown)
        runner.tick(runner.Deps(self.e2e.web, self.e2e.tg, track.Ledger(), T(2026, 12, 9, 21, 50)))
        runner.tick(runner.Deps(self.e2e.web, self.e2e.tg, track.Ledger(), T(2026, 12, 10, 21, 50)))
        self.info = {u["ticker"]: u for u in universe.load()}
        self.sent_before = len(self.e2e.tg.sent)

    def tick(self, now, answers):
        lg = track.Ledger()
        client = test_ai.FakeClient(answers)
        ai = ai_analyst.Analyst(client, self.e2e.web, lg, self.info, now)
        res = runner.tick(runner.Deps(self.e2e.web, self.e2e.tg, lg, now, ai=ai))
        return res, lg, client

    def new_messages(self):
        return self.e2e.tg.sent[self.sent_before:]

    def test_a_new_earnings_filing_runs_the_ai_once(self):
        cik = self.info["TA"]["cik"]
        self.e2e.web.filings = {cik: fakes.sec_feed("TA CORP", [
            ("0001-26-000001", "8-K", "items 2.02 and 9.01", "2026-12-11T12:05:00-05:00", "https://sec/x")])}
        sell = {"watch": {"verdicts": [test_ai.verdict("TA", "sell", 0.8, True, "results_or_guidance")]}}
        res, lg, client = self.tick(T(2026, 12, 11, 17, 40), sell)            # 12:40 New York, market open
        self.assertEqual(res.get("alarm"), 1)                                  # only RULES+AI holds TA (AI PICKS is cash)
        msgs = [m for m in self.new_messages() if "ALARM" in m]
        self.assertTrue(msgs and "new 8-K" in msgs[0] and "SELL ALL" in msgs[0])
        sig = [s for s in lg.find(ticker="TA") if s["trigger"] == "alarm"]
        self.assertTrue(sig and sig[0]["action"] == "SELL_ALL")
        self.assertEqual(bookmod.Book("rules_ai").pending[0]["fill_on"], "2026-12-11")
        self.assertEqual(len(bookmod.Book("rules").pending), 0)                # RULES ignores the alarm

        res, _, client = self.tick(T(2026, 12, 11, 18, 0), sell)              # 15 minutes later: same filing
        self.assertNotIn("alarm", res)
        self.assertEqual(client.briefings, [])

    def test_a_big_move_triggers_and_caps_hold(self):
        days = test_runner.trading_days(dt.date(2026, 11, 2), dt.date(2026, 12, 11))   # quotes end "now"
        closes = {d: 40.0 for d in days}
        closes["2026-12-11"] = 36.0                                             # -10% on the day
        self.e2e.web.charts["TA"] = fakes.chart(closes)
        hold = {"watch": {"verdicts": [test_ai.verdict("TA", "hold", 0.7, False)]}}
        res, _, client = self.tick(T(2026, 12, 11, 17, 40), hold)
        self.assertEqual(res.get("alarm"), 1)
        self.assertTrue(any("-10.0% today" in m for m in self.new_messages()))
        self.assertTrue(any("AI: hold TA" in m for m in self.new_messages()))

        state = runner.load_state()                                             # pretend TA already used its runs
        state["alarm"]["per_stock"]["TA"] = alarm.MAX_RUNS_PER_STOCK
        state["alarm"]["seen"] = []
        state["alarm"]["last_prices"] = None
        runner.save_state(state)
        res, _, client = self.tick(T(2026, 12, 11, 18, 20), hold)
        self.assertEqual(client.briefings, [])
        self.assertTrue(any("listed, not analysed" in m for m in self.new_messages()))

    def test_no_alarm_outside_market_hours(self):
        self.assertFalse(alarm.in_hours(T(2026, 12, 11, 22, 0)))   # 17:00 New York
        self.assertTrue(alarm.in_hours(T(2026, 12, 11, 15, 0)))    # 10:00 New York
        self.assertFalse(alarm.in_hours(T(2026, 12, 12, 15, 0)))   # Saturday


if __name__ == "__main__":
    unittest.main()
