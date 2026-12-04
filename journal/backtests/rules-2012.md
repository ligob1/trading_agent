# Backtest rules-2012

2012-03-12 to 2021-12-31; no AI. Made by `python3 -m backtest.run`; the live runner's code on point-in-time data.

## Pass checks (RULES)

- **FAIL**: beats the equal-weight S&P 500 (RSP) 2012-2021
- **n/a**: beats the equal-weight S&P 500 (RSP) 2022-now
- **FAIL**: beats the S&P 500 (SPY) over the whole run
- **FAIL**: beats AVLV since it started (Sep 2021)
- **PASS**: worst fall at most 35%

## RULES

| Period | | Total | Per year | Worst fall |
|---|---|---|---|---|
| full (2012-03-12 to 2021-12-31) | RULES | +70.2% | +5.6% | -32.7% |
|  | S&P 500 (SPY) | +318.1% | +15.7% | -33.7% |
|  | S&P 500 equal weight (RSP) | +276.3% | +14.5% | -39.0% |
| in sample (2012-03-12 to 2021-12-31) | RULES | +70.2% | +5.6% | -32.7% |
|  | S&P 500 (SPY) | +318.1% | +15.7% | -33.7% |
|  | S&P 500 equal weight (RSP) | +276.3% | +14.5% | -39.0% |
| since avlv (2021-09-23 to 2021-12-31) | RULES | -0.7% | -2.5% | -6.2% |
|  | S&P 500 (SPY) | +7.5% | +30.8% | -4.1% |
|  | S&P 500 equal weight (RSP) | +6.3% | +25.3% | -6.5% |
|  | AVLV | +5.9% | +23.6% | -5.0% |

Trades: 167 buys; sells by reason {"review": 109, "stop": 50, "valuation": 1}; 157 closed, win rate 50.3%, average +1.8% after costs (price only), 35.0% beat the S&P 500 over their own holding period.

## Data coverage (survivorship gap)

- Index members usable (SEC CIK and a Yahoo price): 448 of 497 at the first review, 502 of 505 at the last.
- Screen survivors left out for lack of prices: 17.8%.
- Companies that later disappeared mostly have no free price history, so they could not be bought. They are mainly takeovers (often at a premium) and decliners; the results lean optimistic by an unknown amount, more in the early years.

