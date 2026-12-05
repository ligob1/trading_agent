"""The scheduled runner. Cron calls it every 15 minutes; it works out what is due (New York time) and does it once.

    python3 -m scripts.runner --init --budget-eur 3000    # create the three paper portfolios (once)
    python3 -m scripts.runner                             # what cron runs
    python3 -m scripts.runner --dry-run                   # print the Telegram messages instead of sending them
    python3 -m scripts.runner --force evening             # run the evening window now
    python3 -m scripts.runner --status

Windows: morning 08:30 New York (the AI reads overnight news; idle until the AI layer is switched on) and evening
16:45 (fills, stops, dividends, the screen on review days, rebalances, exits, messages). A missed evening is caught
up when the server is back, for up to five trading days.
"""

import argparse
import atexit
import datetime as dt
import fcntl
import os
import shutil
import sys
import tempfile
import traceback

from . import book as bookmod
from . import (ai_analyst, alarm, config, etf, net, notify_telegram, nyse_calendar, paper_execute, paths, prices,
               report, rules, screen_run, secretstore, signals, track, universe)

try:
    import resource
except ImportError:  # pragma: no cover
    resource = None

# A normal run peaks near 100 MB (one company's SEC facts at a time); the cap is the guard for the other
# applications on the server.
MEMORY_LIMIT_MB = int(os.environ.get("TRADER_MEMORY_LIMIT_MB", "512"))

MORNING = dt.time(8, 30)
EVENING = dt.time(16, 45)
MAX_CATCH_UP = 5
SILENT = ("rules",)  # the control portfolio: in the track record, not in your Telegram
AI_WATCHED = ("rules_ai", "ai_picks")
AI_NEWS_LINE = "AI flags thesis-breaking news (you'll get a message)"
AI_TRIGGER = "AI reviews (sells only for a clear cause) if: "


class Deps:
    """Everything a run needs from outside (replaced in tests)."""

    def __init__(self, web, telegram, ledger, now_utc, log=None, ai=None):
        self.web, self.telegram, self.ledger, self.now_utc = web, telegram, ledger, now_utc
        self.log = log or (lambda msg: None)
        self.ai = ai


# ---------------------------------------------------------------- state and timing

def state_path():
    return os.path.join(paths.STATE, "runner.json")


def load_state():
    return config.read_json(state_path(), {"done": {}, "first_build": {}, "errors": {}})


def save_state(state):
    config.write_json(state_path(), state)


def evening_days_due(now_utc, state):
    """Trading days whose evening run is due, oldest first (at most MAX_CATCH_UP)."""
    ny = nyse_calendar.to_new_york(now_utc)
    today = ny.date()
    latest = today if nyse_calendar.is_trading_day(today) and ny.time() >= EVENING \
        else nyse_calendar.previous_trading_day(today)
    done = state["done"].get("evening")
    if not done:
        # The very first run: on a trading day, wait for its evening so the first build uses that day's close (the
        # fills land on the same next close either way); otherwise do the last trading day now.
        if nyse_calendar.is_trading_day(today) and ny.time() < EVENING:
            return []
        return [latest]
    days, d = [], latest
    while d.isoformat() > done and len(days) < MAX_CATCH_UP:
        days.append(d)
        d = nyse_calendar.previous_trading_day(d)
    return sorted(days)


def morning_due(now_utc, state):
    ny = nyse_calendar.to_new_york(now_utc)
    d = ny.date()
    if nyse_calendar.is_trading_day(d) and MORNING <= ny.time() < nyse_calendar.OPEN \
            and state["done"].get("morning") != d.isoformat():
        return d
    return None


def iso_z(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- setup

def init(budget_eur, eur_per_usd):
    """Create the paper portfolios (the same euro budget each) and the screen rules."""
    for name in paths.PORTFOLIOS:
        if name == etf.NAME:
            etf.ensure_book(budget_eur, eur_per_usd)
            continue
        cfg = config.portfolio_config(float(budget_eur) / float(eur_per_usd), budget_eur)
        if name == "ai_picks":
            cfg["pe_exit"] = None  # its exits are the stop, the AI's own triggers and a broken thesis
        bookmod.Book.create(name, cfg)
    config.load_rules()
    state = load_state()
    state["first_build"] = {n: False for n in paths.PORTFOLIOS if n != etf.NAME}
    save_state(state)


# ---------------------------------------------------------------- market data

def market_data(deps, symbols, day):
    """symbols: {book ticker: Yahoo symbol}. Returns (bars, dividends, closes, eur_per_usd by date, splits)."""
    bars, divs, closes, splits = {}, {}, {}, {}
    start = day - dt.timedelta(days=14)
    for t, ysym in sorted(symbols.items()):
        try:
            h = prices.history(deps.web, ysym, start, day, ttl=1800)
        except (prices.PriceError, net.HttpError) as e:
            deps.log("no prices for %s: %s" % (t, e))
            continue
        bars[t] = {b["date"]: b for b in h["bars"]}
        divs[t] = h["dividends"]
        splits[t] = h["splits"]
        past = [b for b in h["bars"] if b["date"] <= day.isoformat()]
        if past:
            closes[t] = past[-1]["close"]
    fx = prices.history(deps.web, "EURUSD=X", start, day, ttl=1800)
    rates = {b["date"]: 1.0 / b["close"] for b in fx["bars"] if b["close"]}
    if not rates:
        raise prices.PriceError("no EUR/USD rate")
    rates["latest"] = rates[max(k for k in rates)]
    return bars, divs, closes, rates, splits


# ---------------------------------------------------------------- signals

def _buy_reasons(t, screen):
    m = (screen or {}).get("metrics", {}).get(t) or {}
    rank = (screen or {}).get("ranked", []).index(t) + 1 if t in (screen or {}).get("ranked", []) else None
    bits = []
    if rank:
        bits.append("screen rank %d" % rank)
    if m.get("pe"):
        bits.append("P/E %.1f" % m["pe"])
    if m.get("operating_margin") is not None:
        bits.append("operating margin %.1f%%" % m["operating_margin"])
    if m.get("revenue_growth_yoy") is not None:
        bits.append("revenue %s y/y" % signals.pct(m["revenue_growth_yoy"]))
    return " · ".join(bits)


def _sell_reason(o):
    why = o.get("why") or ""
    if "not in your targets" in why:
        return "no longer among the picks at this review"
    if why.startswith("drifted"):
        return "trimmed back to its equal share (%s)" % why
    return why or "rebalance"


def make_signal(deps, b, o, info, screen, prices_now, rate, trigger, review):
    t = o["symbol"].upper()
    u = info.get(t) or {}
    price = prices_now.get(t)
    name = u.get("name") if t in etf.INFO else (u.get("name") or t).title()  # fund names keep their spelling
    common = dict(created_at=iso_z(deps.now_utc), portfolio=b.name, trigger=trigger, ticker=t, isin=u.get("isin"),
                  name=name, price_at_signal=price, status="pending")
    ai = o.get("_ai") or {}
    if ai:
        common.update(sources=ai.get("sources") or [], ai_confidence=ai.get("confidence"))
    if o["side"] == "buy":
        amount = float(o["notional"])
        extra = [AI_TRIGGER + e for e in ai.get("exit_triggers") or []] + ([AI_NEWS_LINE] if b.name in AI_WATCHED else [])
        stop_pct = b.cfg.get("stop_loss_pct")
        if o.get("savings_plan"):
            reasons = o["why"]
        else:
            reasons = ("AI: " + ai["thesis"]) if ai.get("thesis") else _buy_reasons(t, screen)
        return deps.ledger.add(action="BUY", amount_usd=amount, amount_eur=round(amount * rate, 2),
                               stop_price=round(price * (1 - stop_pct / 100.0), 4) if price and stop_pct else None,
                               conditions=signals.buy_conditions(b.cfg, price, rate, review, extra)
                               if price and stop_pct else [],
                               reasons=reasons, **common)
    qty = float(o["qty"])
    amount = o.get("_usd") or (qty * price if price else None)
    return deps.ledger.add(action="SELL_ALL" if o.get("sell_all") else "SELL", qty=qty, amount_usd=amount,
                           amount_eur=round(amount * rate, 2) if amount else None, reasons=_sell_reason(o),
                           closes=(b.meta.get(t) or {}).get("signal_id"), **common)


def queue(deps, b, orders, info, screen, prices_now, rate, trigger, review):
    """Risk-check a batch, turn the passed orders into signals and pending paper orders. Returns
    (signal ids, blocked lines)."""
    passed, blocked, _ = rules.risk_check(b, orders, prices_now, iso_z(deps.now_utc), deps.now_utc)
    ids = []
    fill_on = paper_execute.fill_day(deps.now_utc).isoformat()
    for o in passed:
        sid = make_signal(deps, b, o, info, screen, prices_now, rate, trigger, review)
        pend = {k: v for k, v in o.items() if not k.startswith("_")}
        pend.update(signal_id=sid, fill_on=fill_on)
        b.pending.append(pend)
        ids.append(sid)
    b.save()
    lines = ["%s %s: %s" % (o["side"], o["symbol"], "; ".join(reasons)) for o, reasons in blocked]
    return ids, lines


# ---------------------------------------------------------------- the evening window

def ensure_etf_book(deps, day):
    """Servers set up before the ETF plan existed get its book on their next evening, with the same euro budget."""
    if etf.exists():
        return
    fx = prices.history(deps.web, "EURUSD=X", day - dt.timedelta(days=14), day, ttl=1800)
    rules_cfg = bookmod.Book("rules").cfg
    etf.ensure_book(rules_cfg.get("budget_eur") or 3000, 1.0 / fx["bars"][-1]["close"])
    deps.log("created the ETF portfolio")


def load_info():
    """Index members plus the ETF plan's funds: {ticker: row}."""
    info = {u["ticker"]: u for u in universe.load()}
    info.update(etf.INFO)
    return info


def run_evening(deps, day, state, catch_up=False):
    ensure_etf_book(deps, day)
    books = {n: bookmod.Book(n) for n in paths.PORTFOLIOS}
    uni = universe.load()
    info = {u["ticker"]: u for u in uni}
    info.update(etf.INFO)
    if deps.ai is not None:
        deps.ai.info = info
    spec = config.load_rules()
    held = set()
    for b in books.values():
        held |= set(b.holdings()) | b.pending_tickers()
    symbols = {t: (info.get(t) or {}).get("yahoo") or prices.yahoo_symbol(t) for t in held}
    symbols["SPY"] = "SPY"
    if not etf.complete(books[etf.NAME]):
        symbols.update({f["ticker"]: f["yahoo"] for f in etf.FUNDS})  # an instalment may fall due tonight
    bars, divs, closes, rates, splits = market_data(deps, symbols, day)
    rate = rates["latest"]
    sections = {n: [] for n in books}

    for n, b in books.items():
        split_notes = ["Split %s %g:1 on %s: shares, entry and stop adjusted" % (t, r, d)
                       for t, d, r in paper_execute.apply_splits(b, splits, day)]
        sections[n].append(("", split_notes))
        fills = paper_execute.execute_due(b, bars, rates, day, deps.ledger)
        stops = paper_execute.check_stops(b, bars, day, rates, deps.ledger, iso_z(deps.now_utc))
        credited = paper_execute.credit_dividends(b, divs, day)
        sections[n].append(("Paper fills", [signals.fill_line(e, rate) for e in fills if e["kind"] == "fill"] +
                            ["  #%s not filled: %s" % (e["order"]["signal_id"], e["why"])
                             for e in fills if e["kind"] == "skipped"]))
        sections[n].append(("", [signals.stop_line(e) for e in stops]))
        sections[n].append(("", ["Dividend %s: %s after withholding" % (t, signals.eur(v * rate))
                                 for t, _, v in credited]))

    review_day = day in nyse_calendar.rebalance_days(day.year)
    first = {n: not state["first_build"].get(n, True) for n in ("rules", "rules_ai")}
    screen = None
    if review_day or any(first.values()):
        screen = screen_run.run(deps.web, uni, spec, day, log=deps.log)
        screen_run.save(screen)
    else:
        screen = screen_run.latest()
    next_review = nyse_calendar.next_rebalance_day(day + dt.timedelta(days=1))
    px = dict((screen or {}).get("prices") or {})
    px.update(closes)

    for n in ("rules", "rules_ai"):
        b = books[n]
        orders, notes = [], []
        if screen and (review_day or first[n]):
            ranked = list(screen["ranked"])
            if n == "rules_ai":
                if deps.ai is None:
                    notes.append("AI step not active yet: same picks as RULES")
                else:
                    ranked, vet_notes = deps.ai.vet(ranked, screen, b, deps.now_utc - dt.timedelta(days=30))
                    notes.extend(vet_notes)
            orders, chosen, why = rules.rebalance(b, ranked, info, px)
            notes.extend(why)
            if not any("postponed" in w for w in why):
                state["first_build"][n] = True
        if screen:
            orders += [o for o in rules.valuation_exits(b, screen.get("eps_ttm") or {}, closes)
                       if o["symbol"] not in {x["symbol"] for x in orders}]
        trigger = "first_build" if first[n] else ("review" if review_day else "valuation")
        ids, blocked = queue(deps, b, orders, info, screen, px, rate, trigger, next_review)
        new = [deps.ledger.get(i) for i in ids]
        title = {"first_build": "New signals: the first %d picks from the screen" % len(new),
                 "review": "New signals: quarterly review"}.get(trigger, "New signals")
        sections[n].append((title, [signals.buy_line(s) if s["action"] == "BUY" else signals.sell_line(s)
                                    for s in new]))
        sections[n].append(("Blocked by the risk check", blocked))
        sections[n].append(("Notes", notes[:6]))

    b = books[etf.NAME]
    if etf.due(b, day):
        first_instalment = etf.plan(b)["done"] == 0
        ids, blocked = queue(deps, b, etf.orders(b), info, screen, px, rate, "savings_plan", next_review)
        if ids:
            etf.mark_done(b, day)
        new = [deps.ledger.get(i) for i in ids]
        sections[etf.NAME] += [
            ("Savings plan: instalment %d of %d" % (etf.plan(b)["done"], b.cfg.get("instalments", etf.INSTALMENTS)),
             [signals.buy_line(s) for s in new]),
            ("Blocked by the risk check", blocked),
            ("", [etf.SETUP_NOTE % signals.eur(new[0]["amount_eur"])] if first_instalment and new else []),
            ("", ["Hold for the long term: no stop and no sell signals."] if new else [])]

    if deps.ai is None:
        sections["ai_picks"].append(("Notes", ["AI step not active yet: AI PICKS holds cash"]))
    else:
        for n in AI_WATCHED:
            sections[n].extend(ai_watch(deps, books[n], day, bars, px, rate, info, screen, next_review, state,
                                        review=review_day and n == "ai_picks"))


    for n, b in books.items():
        if n in SILENT:
            continue
        value_eur = b.value(closes) * rate
        text = signals.portfolio_message(paths.LABELS[n], deps.now_utc, day, sections[n], value_eur,
                                         b.cfg.get("budget_eur"), catch_up=catch_up)
        if text:
            msg_ids = deps.telegram.send_message(text)
            for s in deps.ledger.find(portfolio=n, status="pending"):
                if not s.get("message_ids"):
                    deps.ledger.update(s["id"], message_ids=msg_ids)
    report.record_values(day, books, closes, rate)
    price_on = make_price_on(deps, info, closes, day)
    try:
        from . import web  # imported here: not even a broken dashboard file can stop a trading window
        web.write_snapshot(deps.ledger, books, closes, rate, price_on, day, deps.now_utc)
    except Exception as e:  # noqa: BLE001
        deps.log("dashboard snapshot failed: %s" % e)
    if nyse_calendar.next_trading_day(day).isocalendar()[1] != day.isocalendar()[1]:
        # the week's last session (Friday, or Thursday before Good Friday): the scoreboard, also proof of life
        deps.telegram.send_message(report.scoreboard(deps.ledger, price_on, day), parse_mode="HTML")
    last = state["done"].get("evening")
    if last and last[:7] != day.isoformat()[:7]:  # first evening of a new month: every signal as CSV
        path = report.export_csv(deps.ledger, os.path.join(paths.JOURNAL, "exports",
                                                           "signals-%s.csv" % last[:7]))
        deps.telegram.send_document(path, caption="All signals up to %s (opens in Excel or Numbers)" % last[:7])
    if last and last[:7] != day.isoformat()[:7] and deps.ai is not None:
        monthly_self_review(deps, day, state, price_on)
    state["done"]["evening"] = day.isoformat()
    save_state(state)
    return sections


def review_material(ledger, name, price_on, since=None):
    """(closed trades, vetoes) of one portfolio for its self-review; `since` (iso) keeps only the newer ones."""
    buys = {s["id"]: s for s in ledger.find(portfolio=name, action="BUY")}
    sells = {s["closes"]: s for s in ledger.find(portfolio=name, action="SELL_ALL", status="filled") if s.get("closes")}
    spy_now = price_on("SPY", None)
    trades = []
    for o in report.buy_outcomes(ledger, price_on):
        if o["portfolio"] != name or o["open"] or (since and o["exit_date"] <= since):
            continue
        b, sell = buys.get(o["id"]) or {}, sells.get(o["id"]) or {}
        now, out = price_on(o["ticker"], None), price_on(o["ticker"], o["exit_date"])
        spy_out = price_on("SPY", o["exit_date"])
        trades.append(dict(o, buy_reason=b.get("reasons"), confidence=b.get("ai_confidence"),
                           triggers=[c[len(AI_TRIGGER):] for c in (b.get("conditions") or [])
                                     if c.startswith(AI_TRIGGER)],
                           exit_trigger=sell.get("trigger"),
                           after_pct=100.0 * (now / out - 1) if now and out else None,
                           spy_after_pct=100.0 * (spy_now / spy_out - 1) if spy_now and spy_out else None))
    vetoes = []
    for v in ledger.find(portfolio=name, action="VETO"):
        d = (v.get("created_at") or "")[:10]
        if since and d <= since:
            continue
        now, spy0 = price_on(v["ticker"], None), price_on("SPY", d)
        vetoes.append({"id": v["id"], "ticker": v["ticker"], "date": d, "reason": v.get("reasons"),
                       "since_pct": 100.0 * (now / v["price_at_signal"] - 1) if now and v.get("price_at_signal") else None,
                       "spy_since_pct": 100.0 * (spy_now / spy0 - 1) if spy_now and spy0 else None})
    return trades[-40:], vetoes[-20:]


def monthly_self_review(deps, day, state, price_on):
    """First evening of a month: each AI portfolio looks back at its closed trades and vetoes and proposes lessons.
    Nothing changes until the owner approves a lesson (then it goes into prompts/lessons.md, logged as a prompt
    change). Skipped while a portfolio has nothing new to look back on."""
    done = state.setdefault("self_review", {})
    month = day.isoformat()[:7]
    for name in AI_WATCHED:
        trades, vetoes = review_material(deps.ledger, name, price_on, done.get(name))
        if not trades and not vetoes:
            continue
        ans = deps.ai.self_review(paths.LABELS[name], day, trades, vetoes)
        if ans is None:
            continue
        done[name] = day.isoformat()
        lines = ["Monthly self-review: %d closed trades and %d vetoes since the last one." % (len(trades), len(vetoes)),
                 "", ans["summary"]]
        if ans["lessons"]:
            lines += ["", "Lessons it proposes (nothing changes unless you approve one; tell Claude, for example "
                          "\"approve P-%s-1\"):" % month]
            for i, l in enumerate(ans["lessons"], 1):
                lines.append("P-%s-%d [%s] %s (evidence: %s)" % (month, i, l["applies_to"], l["lesson"], l["evidence"]))
        else:
            lines += ["", "No lessons proposed."]
        text = "[%s · PAPER] %s" % (paths.LABELS[name], "\n".join(lines))
        folder = paths.ensure_dir(os.path.join(paths.JOURNAL, "lessons"))
        with open(os.path.join(folder, "%s.md" % month), "a", encoding="utf-8") as fh:
            fh.write("## %s, %s\n\n%s\n\n" % (paths.LABELS[name], day.isoformat(), "\n".join(lines)))
        deps.telegram.send_message(text)


def make_price_on(deps, info, closes, day):
    """price_on(ticker, iso date or None) -> close on that day (or the last before it) from Yahoo, cached."""
    cache = {}

    def price_on(t, iso):
        if iso is None and t in closes:
            return closes[t]
        iso = iso or day.isoformat()
        if t not in cache:
            try:
                h = prices.history(deps.web, (info.get(t) or {}).get("yahoo") or prices.yahoo_symbol(t),
                                   day - dt.timedelta(days=500), day, ttl=6 * 3600)
                cache[t] = {b["date"]: b["close"] for b in h["bars"]}
            except (prices.PriceError, net.HttpError):
                cache[t] = {}
        hist = cache[t]
        past = [d for d in hist if d <= iso]
        return hist[max(past)] if past else None
    return price_on


def ai_watch(deps, b, day, bars, px, rate, info, screen, next_review, state, review=False, only=None):
    """The AI's look at a portfolio's holdings; sell signals go through the risk check. Returns sections."""
    since = _since(state, b.name, deps.now_utc)
    orders, notes = deps.ai.watch(b, day, bars, since, review=review, only=only,
                                  metrics=(screen or {}).get("universe_metrics"))
    ids, blocked = queue(deps, b, orders, info, screen, px, rate, "ai_watch", next_review)
    state.setdefault("last_watch", {})[b.name] = iso_z(deps.now_utc)
    new = [deps.ledger.get(i) for i in ids]
    return [("AI: sell signals", [signals.sell_line(s) for s in new]), ("Blocked by the risk check", blocked),
            ("AI notes", notes[:6])]


def _since(state, name, now_utc):
    last = (state.get("last_watch") or {}).get(name)
    if last:
        return dt.datetime.fromisoformat(last.replace("Z", "")) - dt.timedelta(minutes=5)
    return now_utc - dt.timedelta(days=1)


def run_morning(deps, day, state):
    """Before the open: the AI reads overnight news for AI-watched holdings and makes the AI PICKS decisions.
    Signals fill at today's close."""
    if deps.ai is None:
        state["done"]["morning"] = day.isoformat()
        save_state(state)
        return {}
    books = {n: bookmod.Book(n) for n in AI_WATCHED}
    uni = universe.load()
    info = {u["ticker"]: u for u in uni}
    deps.ai.info = info
    held = set()
    for b in books.values():
        held |= set(b.holdings()) | b.pending_tickers()
    symbols = {t: (info.get(t) or {}).get("yahoo") or prices.yahoo_symbol(t) for t in held}
    prev = nyse_calendar.previous_trading_day(day)
    bars, _, closes, rates, _ = market_data(deps, symbols, prev)
    rate = rates["latest"]
    screen = screen_run.latest()
    next_review = nyse_calendar.next_rebalance_day(day)
    sections = {n: [] for n in books}
    for n, b in books.items():
        sections[n].extend(ai_watch(deps, b, prev, bars, closes, rate, info, screen, next_review, state))

    def bars_for(t):
        if t not in bars:
            try:
                h = prices.history(deps.web, (info.get(t) or {}).get("yahoo") or t, prev - dt.timedelta(days=40),
                                   prev, ttl=3600)
                bars[t] = {x["date"]: x for x in h["bars"]}
            except (prices.PriceError, net.HttpError):
                bars[t] = {}
        return bars[t]

    b = books["ai_picks"]
    orders, notes = deps.ai.pick(b, prev, bars_for, closes, rate, screen, _since(state, "ai_picks_pick", deps.now_utc))
    state.setdefault("last_watch", {})["ai_picks_pick"] = iso_z(deps.now_utc)
    px = dict(closes)
    ids, blocked = queue(deps, b, orders, info, screen, px, rate, "ai_pick", next_review)
    new = [deps.ledger.get(i) for i in ids]
    sections["ai_picks"] += [("AI: new signals", [signals.buy_line(s) if s["action"] == "BUY" else signals.sell_line(s)
                                                 for s in new]),
                             ("Blocked by the risk check", blocked), ("AI notes", notes[:6])]
    for n, bk in books.items():
        text = signals.portfolio_message(paths.LABELS[n], deps.now_utc, day, sections[n])
        if text:
            msg_ids = deps.telegram.send_message(text)
            for s in deps.ledger.find(portfolio=n, status="pending"):
                if not s.get("message_ids"):
                    deps.ledger.update(s["id"], message_ids=msg_ids)
    state["done"]["morning"] = day.isoformat()
    save_state(state)
    return sections


# ---------------------------------------------------------------- one cron tick

def command_context(deps):
    """What /report, /open and friends need, built only when a command arrives."""
    books = {n: bookmod.Book(n) for n in paths.PORTFOLIOS if n != etf.NAME or etf.exists()}
    info = load_info()
    day = nyse_calendar.to_new_york(deps.now_utc).date()
    held = set()
    for b in books.values():
        held |= set(b.holdings())
    quotes, _ = prices.quotes(deps.web, sorted((info.get(t) or {}).get("yahoo") or t for t in held))
    by_yahoo = {(info.get(t) or {}).get("yahoo") or t: t for t in held}
    closes = {by_yahoo[k]: q["price"] for k, q in quotes.items() if k in by_yahoo}
    rate = prices.eur_per_usd(deps.web)
    return books, closes, rate, make_price_on(deps, info, closes, day)


def tick(deps, force=None):
    state = load_state()
    try:
        if report.handle_commands(deps, state, lambda: command_context(deps),
                                  nyse_calendar.to_new_york(deps.now_utc).date()):
            save_state(state)
    except Exception as e:  # a command must never stop the trading windows
        deps.log("command handling failed: %s" % e)
        save_state(state)
    if force == "evening":
        ny = nyse_calendar.to_new_york(deps.now_utc).date()
        day = ny if nyse_calendar.is_trading_day(ny) else nyse_calendar.previous_trading_day(ny)
        return {"evening": [run_evening(deps, day, state)]}
    out = {}
    m = morning_due(deps.now_utc, state) if force in (None, "morning") else None
    if m or force == "morning":
        run_morning(deps, m or nyse_calendar.to_new_york(deps.now_utc).date(), state)
        out["morning"] = True
    if force is None and alarm.in_hours(deps.now_utc):
        n = run_alarm(deps, state)
        if n:
            out["alarm"] = n
    days = evening_days_due(deps.now_utc, state) if force is None else []
    for i, d in enumerate(days):
        out.setdefault("evening", []).append(run_evening(deps, d, state, catch_up=i < len(days) - 1))
    return out


def run_alarm(deps, state):
    """One news-alarm check during market hours (cheap when nothing is held). Returns messages sent."""
    books = {n: bookmod.Book(n) for n in alarm.WATCHED}
    if not any(b.holdings() for b in books.values()):
        return 0
    info = {u["ticker"]: u for u in universe.load()}
    if deps.ai is not None:
        deps.ai.info = info
    rate = prices.eur_per_usd(deps.web)
    day = nyse_calendar.to_new_york(deps.now_utc).date()
    sent = alarm.run(deps, state, queue, books, info, rate, nyse_calendar.next_rebalance_day(day))
    save_state(state)
    return len(sent)


def be_a_good_neighbour():
    """Other applications share the server, so this process:
    - runs at low CPU priority;
    - is the first one the kernel kills if the server ever runs out of memory (oom_score_adj 1000; raising your
      own score needs no rights), never someone else's service;
    - can't grow past MEMORY_LIMIT_MB: a runaway allocation fails with MemoryError, which the runner reports.
    Each step is best effort (macOS has no /proc and ignores the cap)."""
    try:
        os.nice(10)
    except OSError:
        pass
    try:
        with open("/proc/self/oom_score_adj", "w") as fh:
            fh.write("1000")
    except OSError:
        pass
    if resource is not None and MEMORY_LIMIT_MB > 0:
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_AS)
            cap = MEMORY_LIMIT_MB * 1024 * 1024
            if hard == resource.RLIM_INFINITY or cap < hard:
                resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
        except (ValueError, OSError):
            pass


def peak_memory_mb():
    """This process's peak resident memory so far, in MB (None where unknown)."""
    if resource is None:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak / (1048576.0 if sys.platform == "darwin" else 1024.0))  # bytes on macOS, KB on Linux


def use_scratch_copy():
    """Point the data at a throw-away copy of trader/ and journal/ (the download cache stays shared), so a dry run
    can't use up the first build or record anything."""
    real_cache = paths.CACHE
    tmp = tempfile.mkdtemp(prefix="trader-dryrun-")
    for src, name in ((paths.TRADER, "trader"), (paths.JOURNAL, "journal")):
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(tmp, name),
                            ignore=shutil.ignore_patterns("cache", "logs", "briefings", "runner.lock"))
    paths.use_root(os.path.join(tmp, "trader"), os.path.join(tmp, "journal"))
    paths.CACHE = real_cache
    atexit.register(shutil.rmtree, tmp, True)
    print("Dry run in a scratch copy (%s, removed at the end): nothing is sent and nothing is saved." % tmp)
    return tmp


def ai_check():
    """(ok, why): one tiny Claude Code call with a schema."""
    client = ai_analyst.ClaudeCode()
    if not client.available():
        return False, "the claude command is not installed for this user"
    try:
        data, _ = client.ask("Answer only through the JSON schema.", "Reply with ok set to true.",
                             {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                              "additionalProperties": False})
    except ai_analyst.AIError as e:
        return False, str(e)
    return bool(data.get("ok")), "answer: %r" % (data,)


def _print_and_log(msg):
    print(msg)
    _log_to_file(msg)


def _log_to_file(msg):
    paths.ensure_dir(paths.LOGS)
    now = nyse_calendar.utc_now()
    with open(os.path.join(paths.LOGS, "runner-%s.log" % now.strftime("%Y-%m")), "a", encoding="utf-8") as fh:
        fh.write("%s %s\n" % (iso_z(now), msg))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run whatever is due (cron calls this every 15 minutes).")
    ap.add_argument("--init", action="store_true", help="create the three paper portfolios")
    ap.add_argument("--budget-eur", type=float, default=3000, help="euros per paper portfolio (with --init)")
    ap.add_argument("--eur-per-usd", type=float, help="exchange rate for --init (default: today's)")
    ap.add_argument("--dry-run", action="store_true", help="print messages instead of sending them")
    ap.add_argument("--force", choices=["morning", "evening"], help="run this window now")
    ap.add_argument("--now", help="pretend it is this UTC time (ISO), for testing")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--no-ai", action="store_true", help="skip the AI steps for this run")
    ap.add_argument("--enable-ai", action="store_true", help="test Claude Code once, then switch the AI steps on")
    ap.add_argument("--disable-ai", action="store_true", help="switch the AI steps off")
    ap.add_argument("--secrets", help="secrets file")
    a = ap.parse_args(argv)
    be_a_good_neighbour()
    log = _log_to_file
    if a.dry_run:
        use_scratch_copy()
        log = _print_and_log
    paths.ensure_dir(paths.STATE)
    lock = open(os.path.join(paths.STATE, "runner.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # another run is still going
    try:
        secrets = secretstore.load(a.secrets, required=(secretstore.SEC_UA,))
        web = net.Http(sec_user_agent=secrets[secretstore.SEC_UA])
        if a.init:
            rate = a.eur_per_usd or prices.eur_per_usd(web)
            init(a.budget_eur, rate)
            print("Created %s with %s each (rate %.4f EUR per USD)." % (", ".join(paths.PORTFOLIOS),
                                                                       signals.eur(a.budget_eur), rate))
            return 0
        if a.enable_ai or a.disable_ai:
            state = load_state()
            if a.disable_ai:
                state["ai_enabled"] = False
                save_state(state)
                print("AI steps are off.")
                return 0
            ok, why = ai_check()
            if not ok:
                print("Claude Code is not ready: %s" % why, file=sys.stderr)
                return 1
            state["ai_enabled"] = True
            save_state(state)
            print("Claude Code answered; the AI steps are on.")
            return 0
        if a.status:
            state = load_state()
            print("done:", state.get("done"), "| first build:", state.get("first_build"))
            for n in paths.PORTFOLIOS:
                if n == etf.NAME and not etf.exists():
                    print("%-9s not created yet (on the next evening run)" % n)
                    continue
                b = bookmod.Book(n)
                print("%-9s cash $%.2f, %d positions, %d pending" % (n, b.cash, len(b.holdings()), len(b.pending)))
            return 0
        now = dt.datetime.fromisoformat(a.now.replace("Z", "+00:00")).replace(tzinfo=None) if a.now \
            else nyse_calendar.utc_now()
        tg = notify_telegram.DryRun() if a.dry_run else notify_telegram.from_secrets(a.secrets)
        ledger = track.Ledger()
        state = load_state()
        ai = None if a.no_ai or not state.get("ai_enabled") else ai_analyst.make(web, ledger, {}, now, log=log)
        deps = Deps(web, tg, ledger, now, log=log, ai=ai)
        try:
            result = tick(deps, a.force)
            if result:
                log("ran %s (peak memory %s MB)" % (", ".join(sorted(result)), peak_memory_mb()))
        except Exception as e:  # report once a day, keep the details in the log
            log("ERROR %s (peak memory %s MB)\n%s" % (e, peak_memory_mb(), traceback.format_exc()))
            today = nyse_calendar.to_new_york(now).date().isoformat()
            state = load_state()
            if state.get("errors", {}).get("last") != today:
                state.setdefault("errors", {})["last"] = today
                save_state(state)
                tg.send_message("trading_agent: the run failed (%s). Details are in trader/logs/. "
                                "It will retry every 15 minutes." % secretstore.redact(str(e)[:200], secrets))
            return 1
    except (secretstore.SecretsError, bookmod.BookError, universe.UniverseError) as e:
        print("runner: %s" % e, file=sys.stderr)
        return 1
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
