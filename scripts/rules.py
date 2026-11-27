"""Orders from the strategy, and the risk check every batch passes before it becomes a signal.

- rebalance(): the quarterly review (RULES, RULES+AI): targets.choose() picks the names, the pack's
  rebalance.plan() turns them into sells (first) and buys, one equal slot per name, unfilled slots in cash.
- valuation_exits(): sell anything whose P/E rose above pe_exit (RULES, RULES+AI).
- risk_check(): the pack's patched check.py; only PASS orders go on.
"""

from . import nyse_calendar, pack, targets


def rebalance(book, ranked, info, prices):
    """(orders, chosen, notes). Needs a price for every held and chosen ticker."""
    cfg = book.cfg
    notes = []
    if book.pending:
        return [], [], ["rebalance postponed: %d orders are still waiting for their fill" % len(book.pending)]
    held = book.holdings()
    no_price = sorted(t for t in held if not prices.get(t))
    if no_price:
        return [], [], ["rebalance postponed: no price for %s" % ", ".join(no_price)]
    priced = [t for t in ranked if prices.get(t)]
    if len(priced) < len(ranked):
        notes.append("left out for lack of a price: %s" % ", ".join(t for t in ranked if not prices.get(t)))
    chosen, why = targets.choose(priced, held, info, cfg["top_n"], cfg["keep_rank"], cfg["max_per_sector"])
    notes.extend(why)
    plan_cfg = dict(cfg, max_position_pct=targets.slot_cap_pct(cfg["cash_buffer_pct"], cfg["top_n"]))
    res = pack.rebalance().plan(book.portfolio, prices, targets.weights(chosen), plan_cfg,
                                band=cfg["rebalance_band_pct"], sell_untracked=True)
    notes.extend(res["notes"])
    return res["orders"], chosen, notes


def valuation_exits(book, eps_ttm, prices):
    """Full exits for holdings whose P/E (price / trailing EPS, today's share basis) is above pe_exit."""
    orders = []
    limit = float(book.cfg.get("pe_exit", 30))
    for t, shares in sorted(book.holdings().items()):
        eps, price = eps_ttm.get(t), prices.get(t)
        if not eps or eps <= 0 or not price or any(o["symbol"] == t for o in book.pending):
            continue
        pe = price / eps
        if pe > limit:
            orders.append({"symbol": t, "side": "sell", "qty": pack.rebalance().fmt_qty_exact(shares),
                           "sell_all": True, "type": "market", "time_in_force": "day",
                           "why": "P/E %.1f is above %s" % (pe, ("%g" % limit))})
    return orders


def risk_check(book, orders, prices, prices_as_of, now_utc):
    """(passed orders, [(order, reasons)] blocked, warnings), checked as one batch in order."""
    if not orders:
        return [], [], []
    today = nyse_calendar.to_new_york(now_utc).date().isoformat()
    res = pack.check().check(orders, book.cfg, book.portfolio, prices, state=None, today=today,
                             prices_as_of=prices_as_of, batch_created_at=today, now=now_utc)
    passed, blocked = [], []
    for o, r in zip(orders, res["results"]):
        if r["verdict"] == "PASS":
            passed.append(o)
        else:
            blocked.append((o, r["reasons"]))
    return passed, blocked, res["warnings"]
