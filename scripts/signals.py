"""Telegram texts: plain text (no markup to escape), one message per portfolio per run.

Every recommendation carries its track-record id, the ISIN for searching in Trade Republic, the euro amount and,
for buys, the conditions to sell.
"""

import datetime as dt

from . import nyse_calendar

FOOTER = "Paper trading: fills are simulated at the next close. Not financial advice."


def eur(x):
    return "€{:,.0f}".format(float(x)).replace(",", " ")


def usd(x):
    x = float(x)
    return ("${:,.2f}" if x < 1000 else "${:,.0f}").format(x)


def pct(x):
    return ("%+.1f%%" % x) if x is not None else "n/a"


def day_label(d):
    if isinstance(d, str):
        d = dt.date.fromisoformat(d)
    return "%d %s %d" % (d.day, d.strftime("%b"), d.year)


def berlin_clock(now_utc):
    return nyse_calendar.to_berlin(now_utc).strftime("%H:%M")


def buy_conditions(cfg, price_usd, eur_per_usd, review_day, extra=()):
    """The 'SELL IF' lines for a buy, in the order the owner would act on them."""
    stop = float(price_usd) * (1 - float(cfg.get("stop_loss_pct", 20)) / 100.0)
    out = ["price below ≈ %s (%s, −%g%%) → set this as a stop order in Trade Republic"
           % (eur(stop * eur_per_usd) if stop * eur_per_usd >= 10 else "€%.2f" % (stop * eur_per_usd),
              usd(stop), float(cfg.get("stop_loss_pct", 20)))]
    if cfg.get("pe_exit") and "pe_exit" not in (extra or ()):
        out.append("P/E above %g" % float(cfg["pe_exit"]))
    out.extend(e for e in (extra or ()) if e != "pe_exit")
    out.append("drops out at the next review (%s)" % day_label(review_day))
    return out


def buy_line(sig):
    lines = ["BUY  #%s  %s (%s · %s)  %s" % (sig["id"], sig.get("name") or sig["ticker"], sig["ticker"],
                                            sig.get("isin") or "no ISIN", eur(sig.get("amount_eur") or 0))]
    if sig.get("reasons"):
        lines.append("  Why: %s" % sig["reasons"])
    conds = sig.get("conditions") or []
    for i, c in enumerate(conds):
        lines.append(("  SELL IF: " if i == 0 else "           ") + c)
    return "\n".join(lines)


def sell_line(sig):
    what = "SELL ALL" if sig["action"] == "SELL_ALL" else "SELL %s" % eur(sig.get("amount_eur") or 0)
    return "%s  #%s  %s (%s · %s)  reason: %s" % (what, sig["id"], sig.get("name") or sig["ticker"], sig["ticker"],
                                                 sig.get("isin") or "no ISIN", sig.get("reasons") or "rebalance")


def fill_line(ev, eur_per_usd):
    o = ev["order"]
    verb = "bought" if o["side"] == "buy" else "sold"
    line = "  #%s %s %.4g %s at %s (%s total, fee %s)" % (
        o["signal_id"], verb, ev["qty"], o["symbol"], usd(ev["price"]), eur(ev["qty"] * ev["price"] * eur_per_usd),
        "€%.2f" % (ev["fee"] * eur_per_usd))
    if ev.get("stop"):
        line += " · stop now %s (≈ %s)" % (usd(ev["stop"]), "€%.2f" % (ev["stop"] * eur_per_usd))
    return line


def stop_line(ev):
    how = "the price opened below the stop" if ev["gap"] else "the price reached the stop"
    return ("STOP  #%s  %s sold at %s: %s. In Trade Republic your stop order would have done this by itself."
            % (ev["signal_id"], ev["ticker"], usd(ev["price"]), how))


def portfolio_message(label, now_utc, day, sections, value_eur=None, start_eur=None, ai_note=None, catch_up=False):
    """sections: [(title, [lines])]; empty sections are left out. Returns None when there is nothing to say."""
    body = [(t, ls) for t, ls in sections if ls]
    if not body:
        return None
    head = "[%s · PAPER] %s, %s Berlin" % (label, day_label(day), berlin_clock(now_utc))
    if catch_up:
        head += " (catching up on a missed run)"
    out = [head]
    if ai_note:
        out.append(ai_note)
    for title, lines in body:
        out.append("")
        if title:
            out.append(title)
        out.extend(lines)
    if value_eur is not None and start_eur:
        out.append("")
        out.append("Portfolio %s (%s since start)" % (eur(value_eur), pct(100.0 * (value_eur / start_eur - 1))))
    out.append(FOOTER)
    return "\n".join(out)

