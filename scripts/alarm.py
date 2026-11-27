"""The news alarm: during US market hours, scripts (no AI) watch the holdings of the AI-watched portfolios.

Every 15 minutes: new important SEC filings (the pack's trader-news list: earnings, bankruptcy, restatements,
officer changes...). Every 30 minutes: prices (a move of 8% or more from the previous close, or a price through
the stop). A trigger runs the AI watch for that one stock at once; each event fires once, and the AI runs at most
2 times per stock and 8 times per day. RULES ignores the alarm (its only intraday exit is the stop).
"""

import datetime as dt

from . import collect, nyse_calendar, pack, paths, prices, signals

FILINGS_EVERY = dt.timedelta(minutes=14)   # a little under 15 so a 15-minute cron never skips a beat
PRICES_EVERY = dt.timedelta(minutes=29)
MOVE_PCT = 8.0
MAX_RUNS_PER_STOCK = 2
MAX_RUNS_PER_DAY = 8
WATCHED = ("rules_ai", "ai_picks")


def in_hours(now_utc):
    return nyse_calendar.market_open(now_utc)


def _state(state, day):
    a = state.setdefault("alarm", {})
    if a.get("day") != day:
        a.clear()
        a.update(day=day, runs=0, per_stock={}, seen=[], last_filings=None, last_prices=None, listed=[])
    return a


def _due(last, every, now_utc):
    return not last or now_utc - dt.datetime.fromisoformat(last) >= every


def find_triggers(web, books, info, now_utc, a):
    """[(ticker, portfolio, event text, links)] for new filings and big moves; updates `a` (seen ids, timestamps)."""
    news = pack.news()
    held = {}
    for b in books.values():
        for t in b.holdings():
            held.setdefault(t, []).append(b)
    triggers = []
    if _due(a.get("last_filings"), FILINGS_EVERY, now_utc):
        a["last_filings"] = now_utc.isoformat()
        for t in sorted(held):
            u = info.get(t) or {}
            try:
                items = news.parse_sec_atom(web.get(news.SEC_FEED % (str(u.get("cik") or 0).zfill(10), "8-K", 5),
                                                    ttl=600), t)
            except Exception:  # one bad feed must not stop the others
                continue
            for it in items:
                when = it.get("time")
                if not it.get("important") or it["id"] in a["seen"] or not when:
                    continue
                if when.astimezone(dt.timezone.utc).replace(tzinfo=None) < now_utc - dt.timedelta(hours=24):
                    continue
                a["seen"].append(it["id"])
                triggers.append((t, "new %s: %s" % (it.get("form", "filing"), collect._clean(it.get("title"), 160)),
                                 [it.get("link")]))
    if _due(a.get("last_prices"), PRICES_EVERY, now_utc):
        a["last_prices"] = now_utc.isoformat()
        for t in sorted(held):
            u = info.get(t) or {}
            try:
                q = prices.quote(web, u.get("yahoo") or t, ttl=300)
            except prices.PriceError:
                continue
            prev = q.get("prev_close")
            if not prev:
                continue
            move = 100.0 * (q["price"] / prev - 1)
            key = "move:%s:%d" % (t, int(move // MOVE_PCT))
            if abs(move) >= MOVE_PCT and key not in a["seen"]:
                a["seen"].append(key)
                triggers.append((t, "%+.1f%% today (now %s)" % (move, signals.usd(q["price"])), []))
            for b in held[t]:
                stop = (b.meta.get(t) or {}).get("stop_price")
                skey = "stop:%s:%s" % (b.name, t)
                if stop and q["price"] <= stop and skey not in a["seen"]:
                    a["seen"].append(skey)
                    triggers.append((t, "price %s is through the stop %s: in Trade Republic the stop order would "
                                        "sell now; the paper portfolio records it at the close" %
                                     (signals.usd(q["price"]), signals.usd(stop)), []))
    return triggers, held


def run(deps, state, queue, books, info, rate, next_review):
    """One alarm check. `queue` is runner.queue. Returns the messages sent."""
    now = deps.now_utc
    day = nyse_calendar.to_new_york(now).date()
    a = _state(state, day.isoformat())
    triggers, held = find_triggers(deps.web, books, info, now, a)
    sent = []
    by_ticker = {}
    for t, event, links in triggers:
        by_ticker.setdefault(t, []).append((event, links))
    for t, events in sorted(by_ticker.items()):
        for b in held[t]:
            lines = ["%s (%s · %s): %s" % ((info.get(t) or {}).get("name", t).title(), t,
                                           (info.get(t) or {}).get("isin") or "no ISIN",
                                           "; ".join(e for e, _ in events))]
            links = [l for _, ls in events for l in ls if l]
            lines += ["  %s" % l for l in links[:3]]
            runs = a["per_stock"].get(t, 0)
            if deps.ai is None:
                lines.append("AI not active: no analysis.")
            elif runs >= MAX_RUNS_PER_STOCK or a["runs"] >= MAX_RUNS_PER_DAY:
                lines.append("AI already ran %d times today%s: listed, not analysed."
                             % (a["runs"] if a["runs"] >= MAX_RUNS_PER_DAY else runs,
                                "" if a["runs"] >= MAX_RUNS_PER_DAY else " for %s" % t))
            else:
                a["per_stock"][t] = runs + 1
                a["runs"] += 1
                bars = {}
                try:
                    h = prices.history(deps.web, (info.get(t) or {}).get("yahoo") or t, day - dt.timedelta(days=40),
                                       day, ttl=900)
                    bars[t] = {x["date"]: x for x in h["bars"]}
                except Exception:
                    pass
                orders, notes = deps.ai.watch(b, day, bars, now - dt.timedelta(days=2), only=[t])
                last = sorted(bars.get(t) or {})
                px = {t: bars[t][last[-1]]["close"]} if last else {}
                ids, blocked = queue(deps, b, orders, info, None, px, rate, "alarm", next_review)
                for sid in ids:
                    lines.append(signals.sell_line(deps.ledger.get(sid)) + " (paper fill at today's close)")
                    deps.ledger.update(sid, note="; ".join(e for e, _ in events)[:300])
                lines += notes + ["Blocked by the risk check: %s" % x for x in blocked]
                if not ids and not notes and not blocked:
                    lines.append("AI: no action.")
            text = "[%s · PAPER] ALARM %s, %s Berlin\n%s\n%s" % (paths.LABELS[b.name], signals.day_label(day),
                                                                signals.berlin_clock(now), "\n".join(lines),
                                                                signals.FOOTER)
            deps.telegram.send_message(text)
            sent.append(text)
    return sent
