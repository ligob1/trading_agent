"""Which way to put a one-off sum into two ETFs works best: all at once, monthly, or monthly plus extra buys on dips.

    python3 -m backtest.etf_plan            # writes journal/backtests/etf-plan.md

The same sum is invested from every month-start since mid-2012 (rolling starts, so no single lucky date decides), and
each plan's value is compared 3 and 5 years later:

- LUMP:    everything on day one, half in each ETF (two orders, EUR 1 each);
- MONTHLY: twelve equal monthly instalments (a Trade Republic savings plan: no fee);
- DIPS:    80% in twelve monthly instalments; 20% kept back and spent in three parts when the S&P 500 ETF is 10%, 20%
           and 30% below its all-time high (once per fall; a new high resets them), each part into whichever ETF is
           further below its own high (EUR 1 per extra order). Unused reserve stays in cash.

Prices: Yahoo closes in dollars of CSPX.L (iShares Core S&P 500, IE00B5BMR087) and VWRA.L (Vanguard FTSE All-World
accumulating, IE00BK5BQT80); before VWRA listed (July 2019) its distributing twin VWRD.L, dividend-adjusted, stands
in. Orders fill at the next session's close. Cash earns nothing (Trade Republic pays interest on cash now, which
would help DIPS a little in recent years).
"""

import datetime as dt
import os
import sys

from scripts import config, net, prices, secretstore

from . import run as btrun

ETFS = (("CSPX", "CSPX.L", None), ("VWRA", "VWRA.L", "VWRD.L"))
BUDGET = 3000.0
FEE = 1.1               # EUR 1 in dollars, roughly
MONTHS = 12
RESERVE_SHARE = 0.2
DIP_STEPS = (10, 20, 30)
HORIZONS = (3, 5)
OUT = os.path.join(btrun.HERE, "..", "journal", "backtests")


def adjusted(http, symbol):
    url = prices.CHART_URL % (symbol, prices._epoch(dt.date(2010, 1, 1)),
                              prices._epoch(btrun.DATA_END + dt.timedelta(days=1)))
    h = prices.parse_chart(http.get_text(url, float("inf")), symbol)
    return {b["date"]: b["adjclose"] for b in h["bars"] if b["adjclose"] and b["date"] <= btrun.DATA_END.isoformat()}


def joined(main, proxy):
    """main's prices, extended back with proxy's moves before main starts."""
    if not proxy:
        return dict(main)
    first = min(main)
    link = max(d for d in proxy if d <= first)
    scale = main[first] / proxy[link]
    out = {d: v * scale for d, v in proxy.items() if d < first}
    out.update(main)
    return out


def load(http):
    series = {}
    for name, sym, proxy in ETFS:
        series[name] = joined(adjusted(http, sym), adjusted(http, proxy) if proxy else None)
    days = sorted(set.intersection(*(set(s) for s in series.values())))
    return days, series


class Sim:
    def __init__(self, days, series, start_i):
        self.days, self.series, self.i0 = days, series, start_i
        self.cash = BUDGET
        self.shares = {n: 0.0 for n in series}
        self.orders = []  # (fill index, etf, dollars, fee)

    def price(self, n, i):
        return self.series[n][self.days[i]]

    def order(self, i, etf, amount, fee):
        if i + 1 < len(self.days) and amount > 0:
            self.orders.append((i + 1, etf, amount, fee))

    def fill(self, i):
        for o in [o for o in self.orders if o[0] == i]:
            _, etf, amount, fee = o
            spend = min(amount, self.cash - fee)
            if spend > 0:
                self.shares[etf] += spend / self.price(etf, i)
                self.cash -= spend + fee
            self.orders.remove(o)

    def value(self, i):
        return self.cash + sum(s * self.price(n, i) for n, s in self.shares.items())


def month_starts(days):
    out, seen = [], set()
    for i, d in enumerate(days):
        if d[:7] not in seen:
            seen.add(d[:7])
            out.append(i)
    return out


def simulate(plan, days, series, start_i, end_i, highs_before):
    sim = Sim(days, series, start_i)
    names = list(series)
    starts = [i for i in month_starts(days) if i >= start_i][:MONTHS]
    high = dict(highs_before)
    done_steps = set()
    reserve_left = BUDGET * RESERVE_SHARE
    step_amount = reserve_left / len(DIP_STEPS)
    for i in range(start_i, end_i + 1):
        sim.fill(i)
        for n in names:
            high[n] = max(high.get(n, 0.0), sim.price(n, i))
        if plan == "LUMP" and i == start_i:
            for n in names:
                sim.order(i, n, BUDGET / len(names) - FEE, FEE)
        elif plan in ("MONTHLY", "DIPS") and i in starts:
            monthly = BUDGET * (1 - (RESERVE_SHARE if plan == "DIPS" else 0)) / MONTHS
            for n in names:
                sim.order(i, n, monthly / len(names), 0.0)
        if plan == "DIPS":
            lead = names[0]
            fall = 100.0 * (1 - sim.price(lead, i) / high[lead])
            if fall < 1e-9:
                done_steps = set()
            for step in DIP_STEPS:
                if fall >= step and step not in done_steps and reserve_left >= step_amount - 0.01:
                    done_steps.add(step)
                    pick = max(names, key=lambda n: 1 - sim.price(n, i) / high[n])
                    sim.order(i, pick, step_amount - FEE, FEE)
                    reserve_left -= step_amount
    return sim.value(end_i)


def study(days, series):
    names = list(series)
    starts = [i for i in month_starts(days) if i > 0]
    res = {"from": days[0], "to": days[-1], "horizons": {}}
    for years in HORIZONS:
        rows = []
        for s in starts:
            target = (dt.date.fromisoformat(days[s]) + dt.timedelta(days=round(365.25 * years))).isoformat()
            ends = [j for j in range(s, len(days)) if days[j] >= target]
            if not ends:
                break
            e = ends[0]
            highs = {n: max(series[n][d] for d in days[:s]) for n in names}
            v = {p: simulate(p, days, series, s, e, highs) for p in ("LUMP", "MONTHLY", "DIPS")}
            rows.append((days[s], v))
        res["horizons"][years] = summarise(rows)
    return res


def summarise(rows):
    def share(a, b):
        return round(100.0 * sum(1 for _, v in rows if v[a] > v[b]) / len(rows), 1)

    def avg_gap(a, b):
        return round(sum(100.0 * (v[a] / v[b] - 1) for _, v in rows) / len(rows), 2)

    def avg_return(p):
        return round(sum(100.0 * (v[p] / BUDGET - 1) for _, v in rows) / len(rows), 1)

    worst = min(rows, key=lambda r: r[1]["DIPS"] / r[1]["MONTHLY"])
    best = max(rows, key=lambda r: r[1]["DIPS"] / r[1]["MONTHLY"])
    return {"starts": len(rows), "first_start": rows[0][0], "last_start": rows[-1][0],
            "avg_return_pct": {p: avg_return(p) for p in ("LUMP", "MONTHLY", "DIPS")},
            "dips_beat_monthly_pct": share("DIPS", "MONTHLY"), "dips_vs_monthly_avg_pct": avg_gap("DIPS", "MONTHLY"),
            "lump_beat_monthly_pct": share("LUMP", "MONTHLY"), "lump_vs_monthly_avg_pct": avg_gap("LUMP", "MONTHLY"),
            "dips_best": [best[0], round(100.0 * (best[1]["DIPS"] / best[1]["MONTHLY"] - 1), 2)],
            "dips_worst": [worst[0], round(100.0 * (worst[1]["DIPS"] / worst[1]["MONTHLY"] - 1), 2)]}


def markdown(res):
    lines = ["# ETF plan: all at once, monthly, or monthly plus dip buys", "",
             "Made by `python3 -m backtest.etf_plan`. Prices %s to %s; EUR 3,000 into CSPX and VWRA (see the module "
             "docstring for the exact rules)." % (res["from"], res["to"]), ""]
    for years, h in res["horizons"].items():
        lines += ["## After %s years (%d monthly starts, %s to %s)" % (years, h["starts"], h["first_start"],
                                                                      h["last_start"]), "",
                  "| Plan | Average gain |", "|---|---|"]
        for p, label in (("LUMP", "All at once"), ("MONTHLY", "12 monthly"), ("DIPS", "Monthly + dip reserve")):
            lines.append("| %s | %+.1f%% |" % (label, h["avg_return_pct"][p]))
        lines += ["",
                  "- Monthly + dips beat plain monthly in %s%% of starts (average %+.2f%%; best %s %+.2f%%, worst %s "
                  "%+.2f%%)." % (h["dips_beat_monthly_pct"], h["dips_vs_monthly_avg_pct"], h["dips_best"][0],
                                 h["dips_best"][1], h["dips_worst"][0], h["dips_worst"][1]),
                  "- All at once beat plain monthly in %s%% of starts (average %+.2f%%)."
                  % (h["lump_beat_monthly_pct"], h["lump_vs_monthly_avg_pct"]), ""]
    return "\n".join(lines)


def main(argv=None):
    secrets = secretstore.load(None, required=(secretstore.SEC_UA,))
    http = net.Http(sec_user_agent=secrets[secretstore.SEC_UA], cache_dir=os.path.join(btrun.CACHE, "http"))
    days, series = load(http)
    res = study(days, series)
    os.makedirs(OUT, exist_ok=True)
    config.write_json(os.path.join(OUT, "etf-plan.json"), res)
    text = markdown(res)
    with open(os.path.join(OUT, "etf-plan.md"), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
