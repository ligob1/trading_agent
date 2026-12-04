"""Backtest RULES on 2012-2026, and replay the AI on months it can't know: the live runner, day by day, in the past.

    python3 -m backtest.run --name rules-2012                                # RULES (and RULES+AI = RULES), no AI
    python3 -m backtest.run --name rules-2012-nostop --no-stop               # the same without the -20% stop
    python3 -m backtest.run --name ai-2026h2 --start 2026-07-01 --ai         # all three portfolios with Claude
    python3 -m backtest.run --name rules-2012 --resume                       # carry on after an interruption
    python3 -m backtest.run --name rules-2012 --summary                      # only rewrite the summary

Every simulated day runs scripts.runner.tick() unchanged: the same screen, portfolio rules, risk check, paper fills,
stops, dividends, splits and AI jobs as the server. Only the web is replaced (backtest/timetravel.py), so the code sees
what was public at that moment. On top, a company whose prices stop (taken over, delisted) is sold at its last close
after ten sessions without a price, as its holders were paid out.

The AI replay starts after the model's training data ends (Opus 5.5: June 2026), so it can't know how those months
went; it sees SEC filings and prices, but no news headlines (old headline feeds aren't available).

Heavy: run it on the Mac, not on the shared server. Downloads go to backtest/cache/, each run's files to
backtest/work/<name>/, and the summary to journal/backtests/<name>.md.
"""

import argparse
import datetime as dt
import os
import sys
import time
import traceback

from scripts import (ai_analyst, book as bookmod, config, net, notify_telegram, nyse_calendar, paper_execute, paths,
                     prices, runner, secretstore, track, universe)

from . import membership, summary, timetravel

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
WORK = os.path.join(HERE, "work")
DATA_END = dt.date(2026, 12, 3)        # the last session whose close was known when the data was downloaded
MODEL = "claude-opus-5-5"              # the model the server uses
MODEL_DATA_ENDS = dt.date(2026, 6, 30)  # its training data ends here (reliable knowledge cutoff)
MORNING_AT = dt.time(8, 35)
EVENING_AT = dt.time(16, 50)
DELISTED_AFTER = 10                    # sessions without a price before a holding is paid out at its last close
LIMIT_WORDS = ("limit", "rate", "overloaded", "529", "quota", "usage", "capacity")


class PatientClient:
    """Claude Code, waiting out usage limits instead of skipping the step (a skipped step would change the replay)."""

    def __init__(self, inner, log, wait=600, max_wait=8 * 3600, sleep=time.sleep):
        self.inner, self.log, self.wait, self.max_wait, self.sleep = inner, log, wait, max_wait, sleep

    def available(self):
        return self.inner.available()

    def ask(self, system, briefing, schema):
        waited = 0
        while True:
            try:
                return self.inner.ask(system, briefing, schema)
            except ai_analyst.AIError as e:
                if waited < self.max_wait and any(w in str(e).lower() for w in LIMIT_WORDS):
                    self.log("Claude is at a limit (%s); waiting %d min" % (str(e)[:120], self.wait // 60))
                    self.sleep(self.wait)
                    waited += self.wait
                    continue
                raise


def settle_delisted(books, day, web, ledger, info, log):
    """Pay out holdings whose prices stopped DELISTED_AFTER sessions ago, at the last close. Returns tickers."""
    done = []
    fx = prices.history(web, "EURUSD=X", day - dt.timedelta(days=14), day)
    rate = 1.0 / fx["bars"][-1]["close"]
    for b in books.values():
        for t, qty in sorted(b.holdings().items()):
            sym = (info.get(t) or {}).get("yahoo") or prices.yahoo_symbol(t)
            try:
                bars = prices.history(web, sym, day - dt.timedelta(days=400), day)["bars"]
            except (prices.PriceError, net.HttpError):
                bars = []
            last = bars[-1] if bars else None
            if last and nyse_calendar.trading_days_between(dt.date.fromisoformat(last["date"]), day) <= DELISTED_AFTER:
                continue
            m = b.meta.get(t) or {}
            price = last["close"] if last else float(m.get("entry_price") or 0) * 0.7
            fee = paper_execute.fee_usd(b.cfg, rate)
            sid = ledger.add(created_at=runner.iso_z(web.now_utc), portfolio=b.name, trigger="delisted",
                             action="SELL_ALL", ticker=t, qty=qty, price_at_signal=price, status="pending",
                             closes=m.get("signal_id"),
                             reasons="no price since %s: paid out at the last close" % (last or {}).get("date"))
            paper_execute._book_fill(b, t, "sell", qty, price, day.isoformat(), fee)
            ledger.record_fill(sid, day.isoformat(), price, qty, fee)
            b.meta.pop(t, None)
            b.pending = [o for o in b.pending if o["symbol"].upper() != t]
            b.save()
            done.append("%s %s" % (b.name, t))
    if done:
        log("%s: paid out after their prices stopped: %s" % (day, ", ".join(done)))
    return done


def trading_days(start, end):
    d = start
    while d <= end:
        if nyse_calendar.is_trading_day(d):
            yield d
        d += dt.timedelta(days=1)


def write_universe(members, day, work, log):
    rows, meta = members.universe(day)
    universe.write(rows, meta, paths.TRADER)
    config.write_json(os.path.join(work, "universe", "%s.json" % day.isoformat()), meta)
    log("%s: universe of %d companies (%d members; no CIK for %d; %d no longer listed)"
        % (day, meta["rows"], meta["members"], len(meta["no_cik"]), len(meta["no_longer_listed"])))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the rules, or replay the AI, with the live runner's code.")
    ap.add_argument("--name", required=True, help="run name (folder under backtest/work/)")
    ap.add_argument("--start", help="first day (default: the first 2012 review day)")
    ap.add_argument("--end", default=DATA_END.isoformat())
    ap.add_argument("--ai", action="store_true", help="with the AI steps (Claude Code on your subscription)")
    ap.add_argument("--no-stop", action="store_true", help="variant without the -20%% stop")
    ap.add_argument("--budget-eur", type=float, default=3000)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--summary", action="store_true", help="only write the summary of a finished run")
    ap.add_argument("--secrets")
    a = ap.parse_args(argv)
    start = dt.date.fromisoformat(a.start) if a.start else nyse_calendar.rebalance_days(2012)[0]
    end = min(dt.date.fromisoformat(a.end), DATA_END)
    if a.ai and start <= MODEL_DATA_ENDS:
        print("An AI replay must start after %s: the model already knows what happened before." % MODEL_DATA_ENDS,
              file=sys.stderr)
        return 2
    work = os.path.join(WORK, a.name)
    for host in net.SEC_HOSTS:  # leave room under SEC's 10 requests a second for a second run at the same time
        net.MIN_INTERVAL[host] = 0.25
    net.MIN_INTERVAL["en.wikipedia.org"] = 3.0  # about 26 old page versions, fetched once
    secrets = secretstore.load(a.secrets, required=(secretstore.SEC_UA,))
    http = net.Http(sec_user_agent=secrets[secretstore.SEC_UA], cache_dir=os.path.join(CACHE, "http"))
    web = timetravel.TimeTravelWeb(http, CACHE, DATA_END)
    paths.use_root(os.path.join(work, "trader"), os.path.join(work, "journal"))
    paths.CACHE = os.path.join(CACHE, "runner")
    if a.summary:
        print(summary.write(a.name, work, web, track.Ledger()))
        return 0
    fresh = not os.path.isdir(work)
    if not fresh and not a.resume:
        print("%s exists: add --resume to carry on, or remove it to start again" % work, file=sys.stderr)
        return 2
    os.makedirs(work, exist_ok=True)
    logf = open(os.path.join(work, "run.log"), "a", encoding="utf-8")

    def log(msg):
        line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    from scripts import web as dashboard
    dashboard.write_snapshot = lambda *args, **kwargs: None  # no dashboard for a backtest
    members = membership.Membership(http, DATA_END)
    tg = notify_telegram.DryRun(open(os.path.join(work, "messages.txt"), "a", encoding="utf-8"))
    ledger = track.Ledger()
    if fresh:
        web.set_now(timetravel.ny_to_utc(start, EVENING_AT))
        fx = prices.history(web, "EURUSD=X", start - dt.timedelta(days=14), start)
        runner.init(a.budget_eur, 1.0 / fx["bars"][-1]["close"])
        if a.no_stop:
            for n in ("rules", "rules_ai", "ai_picks"):  # the ETF plan has no stop anyway
                b = bookmod.Book(n)
                config.write_json(b.path("config.json"), dict(b.cfg, stop_loss_pct=99))
        state = runner.load_state()
        state["ai_enabled"] = bool(a.ai)
        state["backtest"] = {"name": a.name, "start": start.isoformat(), "end": end.isoformat(), "ai": a.ai,
                             "no_stop": a.no_stop, "model": MODEL if a.ai else None}
        runner.save_state(state)
        write_universe(members, start, work, log)
        first = start
    else:
        state = runner.load_state()
        done = state["done"].get("evening")
        first = nyse_calendar.next_trading_day(dt.date.fromisoformat(done)) if done else start
        state.setdefault("backtest", {})["end"] = end.isoformat()  # a resumed run may go further than planned
        runner.save_state(state)
        log("resuming at %s" % first)
    client = PatientClient(ai_analyst.ClaudeCode(model=MODEL), log) if a.ai else None
    calls = failures = 0
    t0 = time.time()
    try:
        for day in trading_days(first, end):
            if day in nyse_calendar.rebalance_days(day.year) and day != start:
                write_universe(members, day, work, log)
            moments = ([MORNING_AT] if a.ai else []) + [EVENING_AT]
            for at in moments:
                now = timetravel.ny_to_utc(day, at)
                web.set_now(now)
                ai = ai_analyst.Analyst(client, web, ledger, {}, now, log) if a.ai else None
                runner.tick(runner.Deps(web, tg, ledger, now, log=log, ai=ai))
                if ai:
                    calls, failures = calls + ai.calls, failures + ai.failures
            books = {n: bookmod.Book(n) for n in paths.PORTFOLIOS}
            info = runner.load_info()
            settle_delisted(books, day, web, ledger, info, log)
            if day.month != nyse_calendar.next_trading_day(day).month:
                vals = {r["portfolio"]: r["value_usd"] for r in summary.read_values() if r["date"] == day.isoformat()}
                log("%s done: %s | %.0f min so far%s" % (
                    day, ", ".join("%s $%s" % kv for kv in sorted(vals.items())), (time.time() - t0) / 60,
                    " | AI calls %d, failed %d" % (calls, failures) if a.ai else ""))
    except KeyboardInterrupt:
        log("stopped by hand; --resume carries on")
        return 1
    except Exception as e:  # noqa: BLE001
        log("ERROR %s\n%s" % (e, traceback.format_exc()))
        return 1
    log("finished in %.0f min" % ((time.time() - t0) / 60))
    print(summary.write(a.name, work, web, ledger))
    return 0


if __name__ == "__main__":
    sys.exit(main())
