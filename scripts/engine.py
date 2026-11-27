"""Point-in-time fundamentals: what the SEC filings said on a given date, on today's share basis.

One code path for the live screen (as of today) and the backtest (as of any past date):

1. keep only facts filed BEFORE the date (the pack's "latest filing wins" logic then makes it point-in-time);
2. divide per-share facts (EPS) by every split after their filing date, so they match Yahoo's split-adjusted
   prices: as-traded price over as-filed EPS breaks between a split and the next filing (NVDA in June 2024 shows
   a P/E near 7.6 instead of 76);
3. run the pack's facts.analyse() and metrics_row() unchanged, then add the derived metrics the rules use.

The one-off check compares net income with operating income over the same four quarters the P/E's EPS comes from:
on the latest quarter alone, a gain two quarters back (FIS selling its Worldpay stake, Q1 2026) still lifted the
twelve-month EPS to a P/E of 4.2 and ranked first. A gain booked inside operating income (Yum Brands selling a
business, Q3 2026: operating income above revenue) shows up as a quarter with an operating margin above 100%.
"""

import datetime as dt

from . import pack

PER_SHARE_UNITS = ("USD/shares",)
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json"


def _iso(d):
    return d.isoformat() if isinstance(d, (dt.date, dt.datetime)) else str(d)


def split_factor_after(splits, filed):
    """Product of split ratios for splits dated after `filed` (ISO dates)."""
    factor = 1.0
    for when, ratio in splits or ():
        if when > filed and ratio:
            factor *= ratio
    return factor


def point_in_time(companyfacts, as_of, splits=()):
    """A filtered copy of companyfacts: facts filed before `as_of`, EPS on today's share basis."""
    cut = _iso(as_of)
    concepts = {c for names in pack.facts().CONCEPTS.values() for c in names}
    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    out = {}
    for concept in concepts & set(gaap):
        units = {}
        for unit, items in (gaap[concept].get("units") or {}).items():
            keep = []
            for f in items:
                filed = f.get("filed")
                if not filed or filed >= cut:
                    continue
                if unit in PER_SHARE_UNITS and splits:
                    factor = split_factor_after(splits, filed)
                    if factor != 1.0:
                        f = dict(f, val=f["val"] / factor)
                keep.append(f)
            if keep:
                units[unit] = keep
        if units:
            out[concept] = {"units": units}
    return {"cik": companyfacts.get("cik"), "entityName": companyfacts.get("entityName"),
            "facts": {"us-gaap": out}}


def _last_four(result, keys):
    """The latest four quarters (the ones the twelve-month EPS comes from) if each has `keys`, else None."""
    last4 = (result.get("rows") or [])[:4]
    if len(last4) < 4 or any(r.get(k) is None for r in last4 for k in keys):
        return None
    if (dt.date.fromisoformat(last4[0]["end"]) - dt.date.fromisoformat(last4[3]["end"])).days >= 300:
        return None  # a quarter is missing in between
    return last4


def ttm_net_minus_operating(result):
    """Net minus operating margin over the latest four quarters, in points of revenue (None when the four quarters
    aren't all there): above 0 means non-operating items such as asset sales lifted the twelve-month earnings."""
    last4 = _last_four(result, ("revenue", "operating_income", "net_income"))
    if last4 is None:
        return None
    revenue = sum(r["revenue"] for r in last4)
    if revenue <= 0:
        return None
    gap = sum(r["net_income"] for r in last4) - sum(r["operating_income"] for r in last4)
    return round(100.0 * gap / revenue, 1)


def metrics(companyfacts, as_of, ticker, splits=(), price=None):
    """One screener row as of `as_of` (the pack's metrics_row plus derived fields), or None when the filings
    known by then can't support one."""
    facts = pack.facts()
    try:
        result = facts.analyse(point_in_time(companyfacts, as_of, splits))
    except facts.FactsError:
        return None
    row = facts.metrics_row(ticker, result)
    nm, om = row.get("net_margin"), row.get("operating_margin")
    row["net_minus_operating_margin"] = round(nm - om, 1) if nm is not None and om is not None else None
    row["net_minus_operating_margin_ttm"] = ttm_net_minus_operating(result)
    last4 = _last_four(result, ("operating_margin",))
    row["max_operating_margin_4q"] = max(r["operating_margin"] for r in last4) if last4 else None
    end = row.get("period_end")
    day = as_of if isinstance(as_of, dt.date) else dt.date.fromisoformat(_iso(as_of)[:10])
    row["data_age_days"] = (day - dt.date.fromisoformat(end)).days if end else None
    if price:
        pack.screen().add_prices([row], {ticker: price})
    return row


def companyfacts(web, cik, ttl=86400):
    """SEC XBRL company facts for a CIK (10 digits)."""
    return web.get_json(FACTS_URL % str(cik).zfill(10), ttl)
