"""The track record in words: how every recommendation did, the Friday scoreboard and the bot's answers.

- record_values(): one row per portfolio per evening in journal/values.csv (with the S&P 500 close), the base for
  portfolio returns.
- buy_outcomes(): each filled BUY until its full exit (or today), after fees, against the S&P 500 over the same days.
- sell_follow_through(), veto_shadow(): what sold or vetoed stocks did afterwards.
- scoreboard(): the Friday table; a group says "too few to judge" until it has 30 closed trades.
- handle_commands(): /report /open /last /signal /help, answered only for your chat id.
"""

import csv
import datetime as dt
import os

from . import nyse_calendar, paths, signals
from .notify_telegram import escape_html

MIN_CLOSED = 30
VALUE_FIELDS = ("date", "portfolio", "value_usd", "value_eur", "cash_usd", "positions", "spy_close", "eur_per_usd")


def values_path():
    return os.path.join(paths.JOURNAL, "values.csv")


def record_values(day, books, closes, rate):
    path = values_path()
    rows = read_values()
    rows = [r for r in rows if r["date"] != day.isoformat()]  # a re-run of the same evening replaces its rows
    for n, b in books.items():
        v = b.value(closes)
        rows.append({"date": day.isoformat(), "portfolio": n, "value_usd": round(v, 2), "value_eur": round(v * rate, 2),
                     "cash_usd": round(b.cash, 2), "positions": len(b.holdings()), "spy_close": closes.get("SPY"),
                     "eur_per_usd": round(rate, 6)})
    paths.ensure_dir(os.path.dirname(path))
    with open(path + ".tmp", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=VALUE_FIELDS)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["date"], r["portfolio"])):
            w.writerow(r)
    os.replace(path + ".tmp", path)


def read_values():
    path = values_path()
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def portfolio_returns(rows=None):
    """{portfolio: {"start", "end", "value_eur", "return_pct", "spy_pct", "excess_pts"}} from values.csv."""
    rows = rows if rows is not None else read_values()
    out = {}
    for n in paths.PORTFOLIOS:
        mine = [r for r in rows if r["portfolio"] == n and _f(r["value_usd"])]
        if not mine:
            continue
        first, last = mine[0], mine[-1]
        ret = 100.0 * (_f(last["value_usd"]) / _f(first["value_usd"]) - 1)
        spy = (100.0 * (_f(last["spy_close"]) / _f(first["spy_close"]) - 1)
               if _f(first["spy_close"]) and _f(last["spy_close"]) else None)
        out[n] = {"start": first["date"], "end": last["date"], "value_eur": _f(last["value_eur"]), "return_pct": ret,
                  "spy_pct": spy, "excess_pts": (ret - spy) if spy is not None else None}
    return out


def buy_outcomes(ledger, price_on):
    """[outcome dicts] for filled BUY signals. price_on(ticker, iso date or None for latest) -> price."""
    sells = {}
    for s in ledger.find(action="SELL_ALL", status="filled"):
        if s.get("closes"):
            sells[(s["portfolio"], s["closes"])] = s
    out = []
    for b in ledger.find(action="BUY", status="filled"):
        exit_sig = sells.get((b["portfolio"], b["id"]))
        exit_day = exit_sig["fill_date"] if exit_sig else None
        # both ends from the same (split-adjusted) price series, so a split in between can't fake a result
        entry, exit_price = price_on(b["ticker"], b["fill_date"]), price_on(b["ticker"], exit_day)
        if not entry or not exit_price:
            entry, exit_price = b["fill_price"], (exit_sig or {}).get("fill_price")
        if not entry or not exit_price:
            continue
        fees = (b.get("fee_usd") or 0) + ((exit_sig or {}).get("fee_usd") or 0)
        invested = (b["fill_price"] or entry) * (b["fill_qty"] or 0)
        costs = (100.0 * fees / invested if invested else 0) + 0.2  # fees plus 10 bps slippage each way
        ret = 100.0 * (exit_price / entry - 1) - costs
        spy0, spy1 = price_on("SPY", b["fill_date"]), price_on("SPY", exit_day)
        spy = 100.0 * (spy1 / spy0 - 1) if spy0 and spy1 else None
        out.append({"id": b["id"], "portfolio": b["portfolio"], "ticker": b["ticker"], "trigger": b["trigger"],
                    "entry_date": b["fill_date"], "exit_date": exit_day, "open": exit_sig is None,
                    "return_pct": ret, "spy_pct": spy, "excess_pts": ret - spy if spy is not None else None,
                    "exit_reason": (exit_sig or {}).get("reasons")})
    return out


def sell_follow_through(ledger, price_after):
    """[(signal, {5: pct, 20: pct, 60: pct})] for filled sells: the stock's move after the sale (negative = the sale
    avoided a fall). price_after(ticker, iso date, sessions) -> price or None."""
    out = []
    for s in ledger.find(status="filled"):
        if s["action"] not in ("SELL", "SELL_ALL") or not s.get("fill_price"):
            continue
        moves = {}
        for n in (5, 20, 60):
            p = price_after(s["ticker"], s["fill_date"], n)
            if p:
                moves[n] = 100.0 * (p / s["fill_price"] - 1)
        out.append((s, moves))
    return out


def veto_shadow(ledger, price_on, outcomes):
    """(vetoed stocks' average move since their veto, approved buys' average return) or None."""
    vetoes = [v for v in ledger.find(action="VETO") if v.get("price_at_signal")]
    moves = []
    for v in vetoes:
        now = price_on(v["ticker"], None)
        if now:
            moves.append(100.0 * (now / v["price_at_signal"] - 1))
    approved = [o["return_pct"] for o in outcomes if o["portfolio"] == "rules_ai"]
    if not moves:
        return None
    return sum(moves) / len(moves), (sum(approved) / len(approved) if approved else None), len(moves)


def _stats(outcomes):
    closed = [o for o in outcomes if not o["open"]]
    wins = [o for o in closed if o["return_pct"] > 0]
    ex = [o["excess_pts"] for o in closed if o["excess_pts"] is not None]
    n = len(ex)
    mean = sum(ex) / n if n else None
    se = ((sum((x - mean) ** 2 for x in ex) / (n - 1)) ** 0.5 / n ** 0.5) if n > 1 else None
    return {"signals": len(outcomes), "closed": len(closed), "win_pct": 100.0 * len(wins) / len(closed) if closed else None,
            "excess_mean": mean, "excess_se": se}


def scoreboard(ledger, price_on, today):
    """The scoreboard as Telegram HTML (a <pre> table)."""
    outcomes = buy_outcomes(ledger, price_on)
    rets = portfolio_returns()
    lines = ["%-9s %8s %8s %8s %4s %4s %5s  %s" % ("", "value", "return", "vs S&P", "buys", "done", "win", "vs S&P per trade")]
    for n in paths.PORTFOLIOS:
        st = _stats([o for o in outcomes if o["portfolio"] == n])
        r = rets.get(n) or {}
        per_trade = ("too few to judge (%d/%d)" % (st["closed"], MIN_CLOSED) if st["closed"] < MIN_CLOSED else
                     "%+.1f ± %.1f pts" % (st["excess_mean"], 2 * (st["excess_se"] or 0)))
        lines.append("%-9s %8s %8s %8s %4d %4d %5s  %s" % (
            paths.LABELS[n], signals.eur(r["value_eur"]) if r.get("value_eur") else "-",
            signals.pct(r.get("return_pct")) if r else "-",
            ("%+.1f" % r["excess_pts"]) if r.get("excess_pts") is not None else "-",
            st["signals"], st["closed"], ("%.0f%%" % st["win_pct"]) if st["win_pct"] is not None else "-", per_trade))
    spy = next((r["spy_pct"] for r in rets.values() if r.get("spy_pct") is not None), None)
    head = "<b>Scoreboard, %s (paper)</b>" % signals.day_label(today)
    tail = []
    if spy is not None:
        tail.append("S&P 500 since the start: %s" % signals.pct(spy))
    shadow = veto_shadow(ledger, price_on, outcomes)
    if shadow:
        vetoed, approved, n = shadow
        tail.append("AI vetoes: %d rejected stocks %s since the veto%s" % (
            n, signals.pct(vetoed), (" vs approved buys %s" % signals.pct(approved)) if approved is not None else ""))
    tail.append("± is about two standard errors: a gap smaller than that can be luck.")
    return "%s\n<pre>%s</pre>\n%s" % (head, escape_html("\n".join(lines)), escape_html("\n".join(tail)))


def open_positions(books, closes, rate):
    out = []
    for n, b in books.items():
        h = b.holdings()
        if not h:
            continue
        out.append("%s:" % paths.LABELS[n])
        for t in sorted(h):
            m = b.meta.get(t) or {}
            p, e = closes.get(t), m.get("entry_price")
            pl = ("%+.1f%%" % (100.0 * (p / e - 1))) if p and e else "n/a"
            stop = m.get("stop_price")
            stop_text = "stop %s (≈ €%.2f)" % (signals.usd(stop), stop * rate) if stop else "no stop (long-term hold)"
            out.append("  %s %s · %s · since %s" % (t, pl, stop_text, m.get("entry_date")))
    return "\n".join(out) or "No open positions."


def describe_signal(s, outcome=None):
    lines = ["#%s %s %s %s (%s) · %s · %s" % (s["id"], paths.LABELS.get(s["portfolio"], s["portfolio"]), s["action"],
                                           s["ticker"], s.get("isin") or "-", s["status"], (s["created_at"] or "")[:16])]
    if s.get("reasons"):
        lines.append("Why: %s" % s["reasons"])
    for c in s.get("conditions") or []:
        lines.append("Sell if: %s" % c)
    if s.get("fill_price"):
        lines.append("Paper fill %s at %s" % (s["fill_date"], signals.usd(s["fill_price"])))
    if outcome:
        lines.append("Result %s%s; S&P 500 same days %s" % (
            signals.pct(outcome["return_pct"]), " (still open)" if outcome["open"] else "",
            signals.pct(outcome["spy_pct"])))
    if s.get("sources"):
        lines.append("Sources: %s" % " ".join(s["sources"][:3]))
    return "\n".join(lines)


HELP = ("/report: the scoreboard\n/open: open positions with stop levels\n/last: the last 10 signals\n"
        "/signal S-0001: one signal in detail\n/help: this list")


def answer(text, ledger, books, closes, rate, price_on, today):
    """(reply text, parse_mode) for one command."""
    parts = (text or "").strip().split()
    cmd = parts[0].lower().split("@")[0] if parts else ""
    if cmd == "/report":
        return scoreboard(ledger, price_on, today), "HTML"
    if cmd == "/open":
        return open_positions(books, closes, rate), None
    if cmd == "/last":
        out = buy_outcomes(ledger, price_on)
        by_id = {o["id"]: o for o in out}
        return "\n\n".join(describe_signal(s, by_id.get(s["id"])) for s in ledger.last(10)) or "No signals yet.", None
    if cmd == "/signal" and len(parts) > 1:
        sid = parts[1].upper().lstrip("#")
        s = ledger.get(sid)
        if not s:
            return "No signal %s." % sid, None
        by_id = {o["id"]: o for o in buy_outcomes(ledger, price_on)}
        return describe_signal(s, by_id.get(s["id"])), None
    return HELP, None


def handle_commands(deps, state, context, today):
    """Answer new bot commands from your chat (other chats are ignored). `context()` -> (books, closes, rate,
    price_on), built only when there is a command. Returns how many were answered."""
    tg = deps.telegram
    if not hasattr(tg, "get_updates"):
        return 0
    updates = tg.get_updates(offset=state.get("bot_offset"))
    answered, ctx = 0, None
    for u in updates:
        state["bot_offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != str(tg.chat_id) or not (msg.get("text") or "").startswith("/"):
            continue
        ctx = ctx or context()
        books, closes, rate, price_on = ctx
        reply, mode = answer(msg["text"], deps.ledger, books, closes, rate, price_on, today)
        tg.send_message(reply, parse_mode=mode)
        answered += 1
    return answered


EXPORT_FIELDS = ("id", "created_at", "portfolio", "trigger", "action", "ticker", "isin", "name", "amount_eur",
                 "amount_usd", "price_at_signal", "stop_price", "status", "fill_date", "fill_price", "fill_qty",
                 "fee_usd", "closes", "ai_confidence", "reasons", "conditions", "sources", "note")


def export_csv(ledger, path):
    """Every signal as CSV (opens in Excel or Numbers)."""
    paths.ensure_dir(os.path.dirname(path))
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=EXPORT_FIELDS, extrasaction="ignore")
        w.writeheader()
        for s in ledger.find():
            row = dict(s)
            for k in ("conditions", "sources"):
                if isinstance(row.get(k), list):
                    row[k] = " | ".join(row[k])
            w.writerow(row)
    return path
