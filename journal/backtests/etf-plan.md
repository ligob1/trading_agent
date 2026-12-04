# ETF plan: all at once, monthly, or monthly plus dip buys

Made by `python3 -m backtest.etf_plan`. Prices 2012-05-22 to 2026-12-03; EUR 3,000 into CSPX and VWRA (see the module docstring for the exact rules).

## After 3 years (139 monthly starts, 2012-06-01 to 2023-12-01)

| Plan | Average gain |
|---|---|
| All at once | +40.1% |
| 12 monthly | +33.5% |
| Monthly + dip reserve | +31.6% |

- Monthly + dips beat plain monthly in 28.1% of starts (average -1.39%; best 2020-03-02 +4.73%, worst 2012-06-01 -6.18%).
- All at once beat plain monthly in 78.4% of starts (average +5.16%).

## After 5 years (115 monthly starts, 2012-06-01 to 2021-12-01)

| Plan | Average gain |
|---|---|
| All at once | +73.4% |
| 12 monthly | +64.4% |
| Monthly + dip reserve | +61.3% |

- Monthly + dips beat plain monthly in 26.1% of starts (average -1.96%; best 2020-03-02 +5.02%, worst 2012-06-01 -7.13%).
- All at once beat plain monthly in 80.9% of starts (average +5.41%).

