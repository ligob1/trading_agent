"""A run's verdict: returns against SPY, the equal-weight S&P 500 (RSP) and AVLV, the plan's pass checks, the trades,
and how much of the index the free data could not price (the survivorship gap).

Benchmarks use Yahoo's dividend-adjusted closes with dividends untaxed, so they are a little generous against the
portfolios (which receive dividends after 15% withholding and pay EUR 1 per order).
"""

import datetime as dt
import json
import os

from scripts import config, paths, report

IN_SAMPLE_END = "2021-12-31"
BENCHMARKS = (("SPY", "S&P 500 (SPY)"), ("RSP", "S&P 500 equal weight (RSP)"), ("AVLV", "AVLV"))
MAX_DRAWDOWN = 35.0
OUT = os.path.join(paths.REPO, "journal", "backtests")


def read_values():
    return report.read_values()


def series(rows, name):
    return sorted((r["date"], float(r["value_usd"])) for r in rows if r["portfolio"] == name and r["value_usd"])


def bench_series(web, symbol):
    """{iso date: dividend-adjusted close} over the whole stored history."""
    chart = web.full_chart(symbol)
    if not chart:
        return {}
    adj = ((chart["res"].get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    return {d: v for d, v in zip(chart["dates"], adj) if v}


def align(points, bench):
    """The benchmark on the portfolio's dates (last close on or before each)."""
    days = sorted(bench)
    out, j, last = [], 0, None
    for d, _ in points:
        while j < len(days) and days[j] <= d:
            last = bench[days[j]]
            j += 1
        if last is not None:
            out.append((d, last))
    return out


def window(points, start, end):
    """Points from the last one on or before `start` up to `end` (so consecutive windows chain)."""
    before = [p for p in points if p[0] <= start]
    first = before[-1][0] if before else start
    return [p for p in points if first <= p[0] <= end]


def stats(points):
    if len(points) < 2:
        return None
    a, b = points[0][1], points[-1][1]
    years = (dt.date.fromisoformat(points[-1][0]) - dt.date.fromisoformat(points[0][0])).days / 365.25
    peak, dd = points[0][1], 0.0
    for _, v in points:
        peak = max(peak, v)
        dd = max(dd, 100.0 * (1 - v / peak))
    return {"from": points[0][0], "to": points[-1][0], "total_pct": round(100.0 * (b / a - 1), 1),
            "cagr_pct": round(100.0 * ((b / a) ** (1 / years) - 1), 2) if years > 0.2 else None,
            "max_drawdown_pct": round(dd, 1)}


def price_on_factory(web):
    """price_on(ticker, iso date) from Yahoo's split-adjusted closes as known today: both ends of a trade from the same
    series, so a split while it was held can't fake a loss (the scoreboard's own rule, scripts/report.py)."""
    cache = {}

    def price_on(t, iso):
        if t not in cache:
            from scripts import etf, prices
            chart = web.full_chart((etf.INFO.get(t) or {}).get("yahoo") or prices.yahoo_symbol(t))
            q = ((chart or {}).get("res") or {}).get("indicators", {}).get("quote") or [{}]
            cache[t] = sorted((d, c) for d, c in zip((chart or {}).get("dates") or [], q[0].get("close") or []) if c)
        past = [c for d, c in cache[t] if iso is None or d <= iso]
        return past[-1] if past else None
    return price_on


def trades(ledger, name, price_on):
    sigs = ledger.find(portfolio=name)
    by_trigger = {}
    for s in sigs:
        if s["action"] in ("SELL", "SELL_ALL") and s["status"] == "filled":
            by_trigger[s["trigger"]] = by_trigger.get(s["trigger"], 0) + 1
    outcomes = [o for o in report.buy_outcomes(ledger, price_on) if o["portfolio"] == name]
    closed = [o for o in outcomes if not o["open"]]
    out = {"buys": len(outcomes), "sells_by_reason": by_trigger, "closed": len(closed),
           "vetoes": sum(1 for s in sigs if s["action"] == "VETO")}
    if closed:
        out["win_rate_pct"] = round(100.0 * sum(1 for o in closed if o["return_pct"] > 0) / len(closed), 1)
        out["avg_closed_pct"] = round(sum(o["return_pct"] for o in closed) / len(closed), 1)
        vs = [o["excess_pts"] for o in closed if o["excess_pts"] is not None]
        if vs:
            out["beat_spy_pct"] = round(100.0 * sum(1 for x in vs if x > 0) / len(vs), 1)
    return out


def coverage(work):
    """How much of the index the data covered: members with a CIK, and screen survivors with prices."""
    folder = os.path.join(work, "universe")
    metas = [config.read_json(os.path.join(folder, f)) for f in sorted(os.listdir(folder))] if os.path.isdir(folder) else []
    screens_dir = os.path.join(paths.TRADER, "screens")
    pass_one = unpriced = 0
    for f in sorted(os.listdir(screens_dir)) if os.path.isdir(screens_dir) else []:
        s = config.read_json(os.path.join(screens_dir, f))
        pass_one += s["counts"]["pass_one"]
        unpriced += sum(1 for n in s.get("notes", []) if "no price history" in n or "no bar on or before" in n)
    out = {"reviews": len(metas)}
    if metas:
        out["members_avg"] = round(sum(m["members"] for m in metas) / len(metas))
        out["usable_avg"] = round(sum(m["rows"] for m in metas) / len(metas))
        out["first_review_usable"] = "%d of %d" % (metas[0]["rows"], metas[0]["members"])
        out["last_review_usable"] = "%d of %d" % (metas[-1]["rows"], metas[-1]["members"])
    if pass_one:
        out["screen_survivors_without_prices_pct"] = round(100.0 * unpriced / pass_one, 1)
    return out


def build(name, work, web, ledger):
    rows = read_values()
    state = config.read_json(os.path.join(paths.STATE, "runner.json"), {})
    info = dict(state.get("backtest") or {})
    if rows:
        info["end"] = max(r["date"] for r in rows)  # how far the run actually got
    benches = {sym: bench_series(web, sym) for sym, _ in BENCHMARKS}
    res = {"name": name, "run": info, "portfolios": {}, "coverage": coverage(work)}
    price_on = price_on_factory(web)
    for n in paths.PORTFOLIOS:
        pts = series(rows, n)
        if len(pts) < 2:
            continue
        end = pts[-1][0]
        periods = {"full": (pts[0][0], end)}
        if pts[0][0] < IN_SAMPLE_END:
            periods["in_sample"] = (pts[0][0], min(IN_SAMPLE_END, end))
        if pts[0][0] < IN_SAMPLE_END < end:
            periods["holdout"] = (IN_SAMPLE_END, end)
        avlv_start = min(benches["AVLV"]) if benches["AVLV"] else None
        if avlv_start and avlv_start > pts[0][0]:
            periods["since_avlv"] = (avlv_start, end)
        p = {"periods": {}, "trades": trades(ledger, n, price_on)}
        for key, (a, b) in periods.items():
            mine = window(pts, a, b)
            row = {"portfolio": stats(mine)}
            for sym, _ in BENCHMARKS:
                bs = align(mine, benches[sym]) if benches[sym] else []
                if bs and bs[0][0] == mine[0][0]:
                    row[sym] = stats(bs)
            p["periods"][key] = row
        res["portfolios"][n] = p
    if not info.get("ai") and "rules" in res["portfolios"]:
        res["checks"] = checks(res["portfolios"]["rules"]["periods"])
    return res


def _cagr(row, key):
    return (row.get(key) or {}).get("cagr_pct")


def checks(periods):
    """The plan's pass checks for RULES (PLAN.md, Phase 3). None = can't be judged with this run."""
    out = []

    def check(label, ok):
        out.append({"check": label, "pass": ok})

    for key, label in (("in_sample", "beats the equal-weight S&P 500 (RSP) 2012-2021"),
                       ("holdout", "beats the equal-weight S&P 500 (RSP) 2022-now")):
        r = periods.get(key) or {}
        a, b = _cagr(r, "portfolio"), _cagr(r, "RSP")
        check(label, None if a is None or b is None else a >= b)
    r = periods.get("full") or {}
    a, b = _cagr(r, "portfolio"), _cagr(r, "SPY")
    check("beats the S&P 500 (SPY) over the whole run", None if a is None or b is None else a >= b)
    r = periods.get("since_avlv") or {}
    a, b = _cagr(r, "portfolio"), _cagr(r, "AVLV")
    check("beats AVLV since it started (Sep 2021)", None if a is None or b is None else a >= b)
    dd = ((periods.get("full") or {}).get("portfolio") or {}).get("max_drawdown_pct")
    check("worst fall at most %d%%" % MAX_DRAWDOWN, None if dd is None else dd <= MAX_DRAWDOWN)
    return out


def _fmt(s, key):
    v = (s or {}).get(key)
    return "-" if v is None else ("%+.1f%%" % v if key != "max_drawdown_pct" else "-%.1f%%" % v)


def markdown(res):
    run = res["run"]
    lines = ["# Backtest %s" % res["name"], "",
             "%s to %s; %s%s. Made by `python3 -m backtest.run`; the live runner's code on point-in-time data."
             % (run.get("start"), run.get("end"), "with the AI (%s)" % run.get("model") if run.get("ai") else "no AI",
                "; without the stop" if run.get("no_stop") else ""), ""]
    if res.get("checks"):
        lines += ["## Pass checks (RULES)", ""]
        for c in res["checks"]:
            mark = {True: "PASS", False: "FAIL", None: "n/a"}[c["pass"]]
            lines.append("- **%s**: %s" % (mark, c["check"]))
        lines.append("")
    names = dict(BENCHMARKS)
    for n, p in res["portfolios"].items():
        if n != "rules" and not run.get("ai"):
            continue  # without the AI, RULES+AI copies RULES and AI PICKS holds cash
        lines += ["## %s" % paths.LABELS[n], "", "| Period | | Total | Per year | Worst fall |", "|---|---|---|---|---|"]
        for key, row in p["periods"].items():
            for who in ["portfolio"] + [s for s, _ in BENCHMARKS]:
                s = row.get(who)
                if not s:
                    continue
                label = paths.LABELS[n] if who == "portfolio" else names[who]
                lines.append("| %s | %s | %s | %s | %s |" % (
                    "%s (%s to %s)" % (key.replace("_", " "), s["from"], s["to"]) if who == "portfolio" else "",
                    label, _fmt(s, "total_pct"), _fmt(s, "cagr_pct"), _fmt(s, "max_drawdown_pct")))
        t = p["trades"]
        lines += ["", "Trades: %d buys; sells by reason %s; %d closed, win rate %s, average %s after costs "
                  "(price only), %s beat the S&P 500 over their own holding period."
                  % (t["buys"], json.dumps(t["sells_by_reason"], sort_keys=True), t["closed"],
                     "%s%%" % t["win_rate_pct"] if "win_rate_pct" in t else "-",
                     "%+.1f%%" % t["avg_closed_pct"] if "avg_closed_pct" in t else "-",
                     "%s%%" % t["beat_spy_pct"] if "beat_spy_pct" in t else "-")]
        if t["vetoes"]:
            lines.append("AI vetoes: %d." % t["vetoes"])
        lines.append("")
    c = res["coverage"]
    if c.get("reviews"):
        lines += ["## Data coverage (survivorship gap)", "",
                  "- Index members usable (SEC CIK and a Yahoo price): %s at the first review, %s at the last."
                  % (c.get("first_review_usable"), c.get("last_review_usable")),
                  "- Screen survivors left out for lack of prices: %s%%." % c.get("screen_survivors_without_prices_pct", 0),
                  "- Companies that later disappeared mostly have no free price history, so they could not be bought. "
                  "They are mainly takeovers (often at a premium) and decliners; the results lean optimistic by an "
                  "unknown amount, more in the early years.", ""]
    return "\n".join(lines)


def write(name, work, web, ledger):
    res = build(name, work, web, ledger)
    os.makedirs(OUT, exist_ok=True)
    config.write_json(os.path.join(OUT, "%s.json" % name), res)
    path = os.path.join(OUT, "%s.md" % name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(markdown(res) + "\n")
    return markdown(res)
