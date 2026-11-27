"""The screen as of one day: point-in-time fundamentals for the whole universe, prices only for the survivors.

Pass 1 applies every rule that needs no price (most companies drop out here). Pass 2 fetches two years of Yahoo bars
for the survivors (for the latest close and the split history), recomputes EPS on today's share basis, adds P/E and
earnings yield, and applies the full rules. Facts count as known on `day` if they were filed on or before it.
"""

import datetime as dt
import json
import os

from . import config, engine, net, pack, paths, prices

COMPACT = ("sector", "operating_margin", "net_margin", "revenue_growth_yoy", "eps_growth_yoy",
           "eps_ttm", "period_end")


def run(web, universe_rows, spec, day, facts_ttl=86400, price_ttl=6 * 3600, log=None):
    log = log or (lambda msg: None)
    screen = pack.screen()
    known_by = day + dt.timedelta(days=1)
    # One company's facts in memory at a time: a full set of company facts can be tens of megabytes parsed, and the
    # server is small. Pass 2 reads the survivors' facts again from the on-disk cache.
    notes, by_cik, rows = [], {}, []
    for i, u in enumerate(universe_rows):
        if i and i % 100 == 0:
            log("screen %s: read the filings of %d of %d companies" % (day, i, len(universe_rows)))
        cik = u["cik"]
        if cik not in by_cik:
            try:
                cf = engine.companyfacts(web, cik, facts_ttl)
                by_cik[cik] = engine.metrics(cf, known_by, u["ticker"])
                del cf
            except net.HttpError as e:
                by_cik[cik] = None
                notes.append("%s: no SEC facts (%s)" % (u["ticker"], e))
        if by_cik[cik]:
            m = dict(by_cik[cik], ticker=u["ticker"])
            m.update(sector=u["sector"], isin=u["isin"], yahoo=u["yahoo"])
            rows.append(m)
    log("screen %s: %d companies with usable filings" % (day, len(rows)))
    first = screen.screen(rows, config.pass_one(spec))
    survivors = [r["ticker"] for r in first if r["passed"]]
    log("screen %s: %d pass the rules that need no price" % (day, len(survivors)))
    info = {u["ticker"]: u for u in universe_rows}
    second_rows, closes, close_dates, eps = [], {}, {}, {}
    for t in survivors:
        u = info[t]
        try:
            hist = prices.history(web, u["yahoo"], day - dt.timedelta(days=730), day, price_ttl)
        except (prices.PriceError, net.HttpError) as e:
            notes.append("%s: no price history (%s)" % (t, e))
            continue
        bars = [b for b in hist["bars"] if b["date"] <= day.isoformat()]
        if not bars:
            notes.append("%s: no bar on or before %s" % (t, day))
            continue
        close = bars[-1]["close"]
        try:
            m = engine.metrics(engine.companyfacts(web, u["cik"], facts_ttl), known_by, t, hist["splits"], price=close)
        except net.HttpError as e:
            notes.append("%s: SEC facts gone between passes (%s)" % (t, e))
            continue
        if not m:
            continue
        m.update(sector=u["sector"], isin=u["isin"], yahoo=u["yahoo"])
        second_rows.append(m)
        closes[t], close_dates[t], eps[t] = close, bars[-1]["date"], m.get("eps_ttm")
    second = screen.screen(second_rows, spec)
    ranked = [r["ticker"] for r in second if r["passed"]]
    log("screen %s: %d pass every rule" % (day, len(ranked)))
    return {"day": day.isoformat(), "ranked": ranked, "rules": spec.get("name"), "rules_version": spec.get("version"),
            "metrics": {r["ticker"]: r["metrics"] for r in second},
            "universe_metrics": {r["ticker"]: {k: r.get(k) for k in COMPACT} for r in rows},
            "scores": {r["ticker"]: r.get("score") for r in second if r["passed"]},
            "fails": {r["ticker"]: r["fails"] for r in second if not r["passed"]},
            "prices": closes, "price_dates": close_dates, "eps_ttm": eps,
            "counts": {"universe": len(universe_rows), "with_filings": len(rows), "pass_one": len(survivors),
                       "passed": len(ranked)}, "notes": notes}


def save(result, folder=None):
    folder = folder or os.path.join(paths.TRADER, "screens")
    return config.write_json(os.path.join(folder, "%s.json" % result["day"]), result)


def latest(folder=None):
    """The most recent saved screen, or None."""
    folder = folder or os.path.join(paths.TRADER, "screens")
    if not os.path.isdir(folder):
        return None
    names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    if not names:
        return None
    with open(os.path.join(folder, names[-1]), encoding="utf-8") as fh:
        return json.load(fh)
