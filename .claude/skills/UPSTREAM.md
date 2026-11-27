# Upstream: trader-skill

These skills are vendored from https://github.com/Jakeschincariol/trader-skill (MIT, see `LICENSE-trader-skill`),
pinned at commit `5189e79b9a480755a3733ac9713f5353981dbe18` (2026-10-14, "The Trader skill: 11 Claude skills, v1.0").

## Taken

trader-alerts, trader-analyst, trader-broker, trader-budget, trader-news, trader-rebalance, trader-risk,
trader-screener, with their tests (`tests/test_<skill>.py`) and fixtures (`tests/fixtures/trader-<skill>/`).

## Left out

trader-copycat, trader-pelosi, trader-tax (other strategies; trader-tax applies US federal tax rules). None of the
kept scripts imports them; they are only mentioned in help texts.

## Local changes

The first commit holds the files exactly as upstream, except `tests/_load.py` (re-rooted to `.claude/skills/`) and
`tests/test_repo.py` (adapted to the 8 kept skills). Every later change to a vendored file is listed here with the
reason, and lands as its own commit.

| File | Change | Why |
|---|---|---|
| `trader-risk/check.py`, `trader-risk/SKILL.md` | Strict config validation (null, 0, NaN, strings and quoted booleans are errors); non-finite numbers never pass; prices older than `max_price_age_hours` and batches not created today are blocked; optional `max_order_pct`; `--now` flag | The audit found every one of these failed open (`tests/test_patch_risk.py`) |
| `trader-rebalance/rebalance.py` | A full exit sells the exact holding rounded down (6 places), is marked `sell_all` and is never skipped as too small; optional `max_order_pct` cap | `fmt_qty` rounded full sales up, so the risk check blocked them as short sales (`tests/test_patch_rebalance.py`) |
| `trader-screener/screen.py` | `add_prices()` also accepts a prices dict | The backtest feeds prices per date without files (`tests/test_patch_rebalance.py`) |
| `trader-analyst/facts.py` | Revenue for a quarter is the largest of the total-revenue concepts; revenue including excise taxes only fills gaps | The first concept tried, `RevenueFromContractWithCustomerExcludingAssessedTax`, is only part of revenue for 26 of the S&P 500 (REITs, insurers, banks): UDR showed $4M instead of $428M a quarter, a 7,720% operating margin (`tests/test_patch_analyst.py`) |
| `trader-broker/SKILL.md` | Description and a note at the top: signals mode, no broker connection may be added; the Alpaca/IBKR text is kept for reference | The owner trades by hand in Trade Republic; no Claude session should try to connect a broker |
