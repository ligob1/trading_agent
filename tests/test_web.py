"""The read-only dashboard: password and lockout, the pages on a real first build, escaping, headers, the chart."""

import base64
import datetime as dt
import os
import tempfile
import unittest

import _load  # noqa: F401
import test_runner
from scripts import config, paths, runner, secretstore, track, web

T = dt.datetime


def basic(password, user="trader"):
    return "Basic " + base64.b64encode(("%s:%s" % (user, password)).encode("utf-8")).decode("ascii")


def secrets_file(**values):
    path = os.path.join(tempfile.mkdtemp(), "secrets.env")
    secretstore.save(values, path)
    return path


class Password(unittest.TestCase):
    def test_hash_and_check(self):
        h = web.hash_password("correct horse battery", iterations=1000)
        self.assertTrue(h.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(web.check_password("correct horse battery", h))
        self.assertFalse(web.check_password("correct horse batterz", h))
        self.assertFalse(web.check_password("anything", "not a hash"))
        self.assertNotEqual(h, web.hash_password("correct horse battery", iterations=1000))   # salted

    def test_set_password(self):
        path = secrets_file(SEC_USER_AGENT="Owner owner@example.com")
        out = []

        def run(*answers):
            it = iter(answers)
            return web.set_password(lambda prompt: next(it), out.append, path)

        self.assertEqual(run("too short"), 1)
        self.assertEqual(run("a long enough password", "a different password"), 1)
        self.assertEqual(run("a long enough password", "a long enough password"), 0)
        values = secretstore.load(path)
        self.assertEqual(values["SEC_USER_AGENT"], "Owner owner@example.com")      # the other secrets stay
        self.assertTrue(web.check_password("a long enough password", values[web.PASSWORD_KEY]))
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn("a long enough password", fh.read())                  # only the hash is stored


class Gate(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "secrets.env")
        self.now, self.slept = [1000.0], []
        self.gate = web.Gate(self.path, clock=lambda: self.now[0], sleep=self.slept.append)

    def set(self, password, stamp):
        secretstore.save({web.PASSWORD_KEY: web.hash_password(password, iterations=1000)}, self.path)
        os.utime(self.path, (stamp, stamp))

    def test_no_password_keeps_it_closed(self):
        self.assertEqual(self.gate.check(basic("anything"), "1.2.3.4"), "no_password")

    def test_right_wrong_and_lockout(self):
        self.set("the right password", 1)
        self.assertEqual(self.gate.check(None, "1.2.3.4"), "unauthorized")             # a first visit, no failure
        self.assertEqual(self.slept, [])
        self.assertEqual(self.gate.check(basic("the right password"), "1.2.3.4"), "ok")
        for _ in range(web.LOCK_AFTER):
            self.assertEqual(self.gate.check(basic("a guess"), "6.6.6.6"), "unauthorized")
        self.assertEqual(len(self.slept), web.LOCK_AFTER)                               # each failure costs a second
        self.assertEqual(self.gate.check(basic("the right password"), "6.6.6.6"), "locked")
        self.assertEqual(self.gate.check(basic("the right password"), "1.2.3.4"), "ok")  # others unaffected
        self.now[0] += web.LOCK_WINDOW + 1
        self.assertEqual(self.gate.check(basic("the right password"), "6.6.6.6"), "ok")

    def test_a_new_password_logs_everyone_out(self):
        self.set("the first password", 1)
        self.assertEqual(self.gate.check(basic("the first password"), "1.2.3.4"), "ok")
        self.set("the second password", 2)
        self.assertEqual(self.gate.check(basic("the first password"), "1.2.3.4"), "unauthorized")
        self.assertEqual(self.gate.check(basic("the second password"), "1.2.3.4"), "ok")


class Pages(unittest.TestCase):
    """Two evenings of the end-to-end fixture: the first build, then its fills."""

    def setUp(self):
        self.e2e = test_runner.EndToEnd("test_first_build_then_fills")
        self.e2e.setUp()
        self.addCleanup(self.e2e.tearDown)
        for t in (T(2026, 12, 9, 21, 50), T(2026, 12, 10, 21, 50)):
            runner.tick(runner.Deps(self.e2e.web, self.e2e.tg, track.Ledger(), t))
        path = secrets_file(**{web.PASSWORD_KEY: web.hash_password("dashboard password", iterations=1000)})
        self.gate = web.Gate(path, sleep=lambda s: None)

    def get(self, url, password="dashboard password", method="GET"):
        status, headers, body = web.respond(method, url, basic(password), "1.2.3.4", self.gate)
        return status, headers, body.decode("utf-8")

    def test_the_evening_run_writes_the_snapshot(self):
        snap = config.read_json(web.snapshot_path())
        self.assertEqual(snap["day"], "2026-12-10")
        self.assertEqual(len(snap["outcomes"]), 22)               # 10 RULES, 10 RULES+AI and 2 ETF buys filled
        self.assertIn("SPY", snap["closes"])
        self.assertIn("TA", snap["closes"])

    def test_every_page(self):
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        for text in ("RULES+AI", "AI PICKS", "too few to judge (0 of 30 closed)", '<svg class="chart wide"'):
            self.assertIn(text, body)
        status, _, body = self.get("/positions")
        self.assertEqual(status, 200)
        self.assertIn("TA CORP", body)
        self.assertIn("≈ €", body)                                 # the stop in euros
        _, _, body = self.get("/signals")
        self.assertIn('href="/signal/S-0001"', body)
        status, _, body = self.get("/signal/s-0011")
        self.assertEqual(status, 200)
        self.assertIn("Sell if", body)
        self.assertIn("still open", body)
        _, _, body = self.get("/screen")
        self.assertIn("Screen of 9 Dec 2026", body)
        self.assertIn("RULES, RULES+AI", body)                     # who holds the pick
        self.assertEqual(self.get("/signal/S-9999")[0], 404)
        self.assertEqual(self.get("/nothing-here")[0], 404)

    def test_the_overview_says_how_fresh_it_is_and_shows_the_etf_plan(self):
        body = self.get("/")[2]
        self.assertIn("as of the close of 10 Dec 2026", body)
        self.assertIn("ETF savings plan", body)
        self.assertIn("held for the long term", body)
        import shutil
        shutil.rmtree(paths.portfolio_dir("etf"))                      # a server set up before the plan existed
        self.assertIn("Starts with the next evening run", self.get("/")[2])

    def test_untrusted_text_is_escaped_and_odd_links_are_not_links(self):
        sid = track.Ledger().add(action="VETO", portfolio="rules_ai", ticker="ZZ", status="shadow",
                                 name="<b>Evil Corp</b>", reasons="<script>alert(1)</script>",
                                 sources=["javascript:alert(2)", "https://www.sec.gov/x?a=1&b=2"])
        for url in ("/signal/%s" % sid, "/signals", "/"):
            body = self.get(url)[2]
            self.assertNotIn("<script>", body, url)
            self.assertNotIn("<b>Evil", body, url)
        body = self.get("/signal/%s" % sid)[2]
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn('href="javascript', body)
        self.assertIn('href="https://www.sec.gov/x?a=1&amp;b=2"', body)

    def test_headers_login_and_read_only(self):
        status, headers, _ = self.get("/")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        status, headers, _ = self.get("/", password="wrong password")
        self.assertEqual(status, 401)
        self.assertIn("Basic", headers["WWW-Authenticate"])
        self.assertEqual(self.get("/", method="POST")[0], 405)
        self.assertEqual(web.HOST, "127.0.0.1")                    # never on a public interface

    def test_open_access_and_robots(self):
        status, headers, body = web.respond("GET", "/", None, "1.2.3.4", web.OpenGate())
        self.assertEqual(status, 200)
        self.assertIn(b"RULES+AI", body)
        self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(web.respond("POST", "/", None, "1.2.3.4", web.OpenGate())[0], 405)   # still read-only
        status, _, body = web.respond("GET", "/robots.txt", None, "1.2.3.4", self.gate)
        self.assertEqual((status, body), (200, b"User-agent: *\nDisallow: /\n"))

    def test_the_ledger_is_opened_read_only(self):
        data = web.Data()
        with self.assertRaises(Exception):
            data.ledger.add(action="BUY", portfolio="rules", ticker="TA", status="pending")


class SnapshotNeverStopsTheRun(unittest.TestCase):
    def test_a_failing_snapshot_is_logged_and_the_evening_completes(self):
        e2e = test_runner.EndToEnd("test_first_build_then_fills")
        e2e.setUp()
        self.addCleanup(e2e.tearDown)
        original = web.write_snapshot
        self.addCleanup(setattr, web, "write_snapshot", original)

        def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        web.write_snapshot = broken
        logs = []
        res = runner.tick(runner.Deps(e2e.web, e2e.tg, track.Ledger(), T(2026, 12, 9, 21, 50), log=logs.append))
        self.assertEqual(list(res), ["evening"])
        self.assertEqual(runner.load_state()["done"]["evening"], "2026-12-09")
        self.assertTrue(any("dashboard snapshot failed: disk full" in m for m in logs))


class Chart(unittest.TestCase):
    def rows(self, days, growth=(0.004, 0.002, 0.0), spy=0.001):
        out = []
        for i in range(days):
            d = (dt.date(2026, 12, 1) + dt.timedelta(days=i)).isoformat()
            for g, n in zip(growth, paths.PORTFOLIOS):
                out.append({"date": d, "portfolio": n, "value_usd": str(3000 * (1 + g) ** i),
                            "spy_close": str(600 * (1 + spy) ** i)})
        return out

    def test_one_evening_is_not_a_chart_yet(self):
        self.assertIn("starts after the second evening run", web.chart(self.rows(1)))

    def test_four_lines_a_legend_end_labels_and_a_table(self):
        out = web.chart(self.rows(30))
        self.assertEqual(out.count('<path class="line'), 8)        # four series, in the wide and the narrow chart
        self.assertIn('<ul class="legend">', out)
        self.assertIn('class="end"', out)                           # the lines end apart: direct labels
        self.assertIn("<details><summary>Table</summary>", out)
        self.assertEqual(out.count('<g class="col">'), 60)          # a hover column per day, in both charts

    def test_lines_that_end_together_get_no_end_labels(self):
        out = web.chart(self.rows(5, growth=(0.0, 0.0, 0.0), spy=0.0))
        self.assertNotIn('class="end"', out)                        # legend, hover and table carry the names

    def test_nice_ticks(self):
        self.assertEqual(web.nice_ticks(-3.2, 7.9), [-5.0, 0.0, 5.0, 10.0])
        self.assertEqual(web.nice_ticks(0.0, 0.0), [-0.25, 0.0, 0.25])
        self.assertEqual(web._tick_label(2.5), "+2.5%")
        self.assertEqual(web._tick_label(-10.0), "-10%")


if __name__ == "__main__":
    unittest.main()
