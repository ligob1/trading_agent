# Backtest rules-2012-nostop

2012-03-12 to 2026-12-03; no AI; without the stop. Made by `python3 -m backtest.run`; the live runner's code on point-in-time data.

## Pass checks (RULES)

- **FAIL**: beats the equal-weight S&P 500 (RSP) 2012-2021
- **PASS**: beats the equal-weight S&P 500 (RSP) 2022-now
- **FAIL**: beats the S&P 500 (SPY) over the whole run
- **PASS**: beats AVLV since it started (Sep 2021)
- **FAIL**: worst fall at most 35%

## RULES

| Period | | Total | Per year | Worst fall |
|---|---|---|---|---|
| full (2012-03-12 to 2026-12-03) | RULES | +271.0% | +9.3% | -48.9% |
|  | S&P 500 (SPY) | +593.3% | +14.1% | -33.7% |
|  | S&P 500 equal weight (RSP) | +451.1% | +12.3% | -39.0% |
| in sample (2012-03-12 to 2021-12-31) | RULES | +82.8% | +6.3% | -48.9% |
|  | S&P 500 (SPY) | +318.1% | +15.7% | -33.7% |
|  | S&P 500 equal weight (RSP) | +276.3% | +14.5% | -39.0% |
| holdout (2021-12-31 to 2026-12-03) | RULES | +103.0% | +15.5% | -30.3% |
|  | S&P 500 (SPY) | +65.8% | +10.8% | -24.5% |
|  | S&P 500 equal weight (RSP) | +46.5% | +8.1% | -21.4% |
|  | AVLV | +83.8% | +13.2% | -19.5% |
| since avlv (2021-09-23 to 2026-12-03) | RULES | +102.6% | +14.6% | -30.3% |
|  | S&P 500 (SPY) | +78.3% | +11.8% | -24.5% |
|  | S&P 500 equal weight (RSP) | +55.7% | +8.9% | -21.4% |
|  | AVLV | +94.7% | +13.7% | -19.5% |

Trades: 203 buys; sells by reason {"review": 200, "valuation": 1}; 195 closed, win rate 55.9%, average +3.1% after costs (price only), 38.5% beat the S&P 500 over their own holding period.

## Data coverage (survivorship gap)

- Index members usable (SEC CIK and a Yahoo price): 448 of 497 at the first review, 502 of 503 at the last.
- Screen survivors left out for lack of prices: 11.8%.
- Companies that later disappeared mostly have no free price history, so they could not be bought. They are mainly takeovers (often at a premium) and decliners; the results lean optimistic by an unknown amount, more in the early years.

