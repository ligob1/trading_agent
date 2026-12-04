"""Paper fills, as close to Trade Republic as daily data allows.

- A signal fills at the first regular-session close after it is sent (same day if sent before the close), with
  slippage (default 10 bps) and the EUR 1 order fee converted at that day's rate.
- A stop order sits at the broker: when a day's low reaches it, the position sells at the stop, or at the open
  when the price gapped below the stop.
- Dividends are credited on their ex-date (for shares bought before it) after withholding.
"""

import datetime as dt
import math

from . import nyse_calendar, pack

D = dt.date.fromisoformat


def fill_day(signal_utc):
    """The trading day whose close fills a signal sent at this UTC moment."""
    ny = nyse_calendar.to_new_york(signal_utc)
    day = ny.date()
    sess = nyse_calendar.session(day)
    if sess and ny.time() < sess[1]:
        return day
    return nyse_calendar.next_trading_day(day)


def fee_usd(cfg, eur_per_usd):
    """EUR order fee in dollars (eur_per_usd: euros one dollar buys)."""
    return float(cfg.get("fee_per_order_eur", 1)) / float(eur_per_usd)


def stop_level(entry_price, cfg):
    """The stop price, or None for a portfolio without a stop (the ETF plan)."""
    if cfg.get("stop_loss_pct") is None and "stop_loss_pct" in cfg:
        return None
    return round(float(entry_price) * (1 - float(cfg.get("stop_loss_pct", 20)) / 100.0), 4)


def _floor6(x):
    return math.floor(float(x) * 1e6 + 1e-6) / 1e6


def _rate(eur_per_usd, day):
    """The EUR-per-USD rate for a day: a single number, or {iso date: rate, "latest": rate}."""
    if isinstance(eur_per_usd, dict):
        return eur_per_usd.get(day) or eur_per_usd["latest"]
    return eur_per_usd


def _entry_price(book, ticker):
    for p in book.portfolio.get("positions", []):
        if p["ticker"].upper() == ticker:
            shares = sum(float(l["shares"]) for l in p.get("lots", []))
            cost = sum(float(l["cost"]) for l in p.get("lots", []))
            return cost / shares if shares else None
    return None


def _book_fill(book, ticker, side, qty, price, day, fee):
    pack.ticket().apply_fill(book.path("portfolio.json"), book.cfg, ticker, side, qty, price, day)
    book.reload_portfolio()
    book.portfolio["cash"] = round(book.cash - fee, 2)


def execute_due(book, bars, eur_per_usd, today, ledger, max_late_days=5):
    """Fill pending orders whose fill day is today or earlier. bars: {ticker: {iso date: bar}};
    eur_per_usd: a rate or {iso date: rate, "latest": rate}. Returns fill events (dicts)."""
    events, keep = [], []
    slip = float(book.cfg.get("slippage_bps", 10)) / 1e4
    for o in book.pending:
        due = o["fill_on"]
        if due > today.isoformat():
            keep.append(o)
            continue
        t = o["symbol"].upper()
        bar = (bars.get(t) or {}).get(due)
        if bar is None:
            if nyse_calendar.trading_days_between(D(due), today) > max_late_days:
                ledger.update(o["signal_id"], status="skipped", note="no price for %s on %s" % (t, due))
                events.append({"kind": "skipped", "order": o, "why": "no price on %s" % due})
            else:
                keep.append(o)
            continue
        fee = 0.0 if o.get("savings_plan") else fee_usd(book.cfg, _rate(eur_per_usd, due))  # savings plans are free
        held = book.holdings().get(t, 0.0)
        if o["side"] == "buy":
            price = bar["close"] * (1 + slip)
            spend = min(float(o["notional"]), book.cash - fee)
            qty = _floor6(spend / price) if spend > 0 else 0.0
        else:
            price = bar["close"] * (1 - slip)
            qty = held if o.get("sell_all") else min(_floor6(o["qty"]), held)
        if qty <= 0:
            ledger.update(o["signal_id"], status="skipped",
                          note="nothing to %s (cash %.2f, held %.6f)" % (o["side"], book.cash, held))
            events.append({"kind": "skipped", "order": o, "why": "nothing to %s" % o["side"]})
            continue
        _book_fill(book, t, o["side"], qty, price, due, fee)
        if o["side"] == "buy":
            m = book.meta.get(t) or {"entry_date": due, "signal_id": o["signal_id"]}
            m["entry_price"] = round(_entry_price(book, t), 4)
            m["stop_price"] = stop_level(m["entry_price"], book.cfg)
            for k in ("exit_triggers", "thesis", "source"):
                if o.get(k):
                    m[k] = o[k]
            book.meta[t] = m
        elif t not in book.holdings():
            book.meta.pop(t, None)
        ledger.record_fill(o["signal_id"], due, price, qty, fee)
        events.append({"kind": "fill", "order": o, "price": price, "qty": qty, "fee": fee, "day": due,
                       "stop": (book.meta.get(t) or {}).get("stop_price") if o["side"] == "buy" else None})
    book.pending = keep
    book.save()
    return events


def day_low(bar):
    """The day's low, unless it is a bad tick: Yahoo has lows like $1.00 on a day that opened at $246 and closed at
    $237 (CSPX.L, 20 Mar 2020). A low under half of both the open and the close is taken as the lower of the two."""
    floor = min(bar["open"], bar["close"])
    return bar["low"] if bar["low"] >= 0.5 * floor else floor


def check_stops(book, bars, today, eur_per_usd, ledger, now_iso):
    """Sell positions whose stop was reached today. Returns stop events (each already in the ledger)."""
    events = []
    day = today.isoformat()
    for t, m in sorted(book.meta.items()):
        bar = (bars.get(t) or {}).get(day)
        stop = m.get("stop_price")
        qty = book.holdings().get(t, 0.0)
        if not bar or not stop or qty <= 0 or day_low(bar) > stop:
            continue
        price = bar["open"] if bar["open"] < stop else stop
        fee = fee_usd(book.cfg, _rate(eur_per_usd, day))
        sid = ledger.add(created_at=now_iso, portfolio=book.name, trigger="stop", action="SELL_ALL", ticker=t,
                         qty=qty, price_at_signal=stop, stop_price=stop, status="pending", closes=m.get("signal_id"),
                         reasons="the price reached the stop (%.2f)" % stop)
        _book_fill(book, t, "sell", qty, price, day, fee)
        ledger.record_fill(sid, day, price, qty, fee)
        book.meta.pop(t, None)
        book.pending = [o for o in book.pending if o["symbol"].upper() != t or o["side"] != "sell"]
        events.append({"kind": "stop", "ticker": t, "price": price, "qty": qty, "fee": fee, "signal_id": sid,
                       "stop": stop, "gap": bar["open"] < stop})
    book.save()
    return events


def credit_dividends(book, dividends, today):
    """dividends: {ticker: [(ex_date, amount per share)]}. Credits ex-dates after the position's entry and after the
    last credited date, up to today. Returns [(ticker, ex_date, net cash)]."""
    keep = 1 - float(book.cfg.get("dividend_withholding_pct", 15)) / 100.0
    day = today.isoformat()
    credited = []
    for t, shares in book.holdings().items():
        m = book.meta.setdefault(t, {})
        since = m.get("dividends_through") or m.get("entry_date") or day
        for ex, amount in dividends.get(t, []):
            if since < ex <= day:
                net = round(shares * float(amount) * keep, 2)
                book.portfolio["cash"] = round(book.cash + net, 2)
                credited.append((t, ex, net))
        m["dividends_through"] = day
    book.save()
    return credited


def apply_splits(book, splits, today):
    """Stock splits for held positions: shares times the ratio, lots' share counts too (cost unchanged), entry and
    stop divided by it, so Yahoo's split-adjusted prices keep matching. Each split is applied once.
    splits: {ticker: [(iso date, ratio)]}. Returns [(ticker, date, ratio)]."""
    day = today.isoformat()
    done = []
    for p in book.portfolio.get("positions", []):
        t = p["ticker"].upper()
        m = book.meta.setdefault(t, {})
        applied = set(m.get("splits_applied") or [])
        for when, ratio in splits.get(t, []):
            if not ratio or ratio == 1 or when in applied or when > day or when <= (m.get("entry_date") or ""):
                continue
            p["shares"] = round(float(p["shares"]) * ratio, 6)
            for lot in p.get("lots", []):
                lot["shares"] = round(float(lot["shares"]) * ratio, 6)
            for k in ("entry_price", "stop_price"):
                if m.get(k):
                    m[k] = round(m[k] / ratio, 4)
            applied.add(when)
            done.append((t, when, ratio))
        m["splits_applied"] = sorted(applied)
    if done:
        book.save()
    return done
