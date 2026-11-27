# Decisions

Every change to the screen rules, the portfolio limits or the AI prompts goes here, with the date and the reason.
A change to the screen rules voids the backtest pass until it is re-run.

## 2026-11-27: version 1 (before any test)

- **Screen "Quality at a reasonable price"** (`scripts/config.py` RULES_SPEC v1): EPS > 0, operating margin >= 15%,
  net margin not above operating margin (earnings not lifted by one-offs), revenue growth >= 0%, latest quarter at most
  200 days old, P/E 4 to 25; ranked by earnings yield (x2), operating margin, revenue growth. Chosen by Claude at the
  owner's request ("choose most suitable"): profitability and value are the best-documented stock factors among the
  metrics the pack computes; round thresholds, fixed before seeing any results. The P/E floor of 4 and the one-off
  rule guard against data errors and one-off gains ranking first; the 200-day rule drops companies whose filings
  stopped.
- **Portfolio rules**: 10 names equal weight, one share class per company, at most 3 per sector, a holding stays while
  it passes and ranks in the top 20, unfilled slots stay cash; 3% cash buffer, 15% hard cap per name, 15% max order,
  minimum order about EUR 100 (keeps Trade Republic's EUR 1 fee at 1% or less).
- **Exits**: stop 20% below entry (a stop order in Trade Republic), P/E above 30 (RULES, RULES+AI), the quarterly
  review; for AI-watched portfolios also an AI-confirmed broken thesis (confidence >= 0.6) and, for AI PICKS, the exit
  triggers the AI gave when buying.
- **Calendar**: reviews on the first trading day on or after Mar 10, May 20, Aug 20, Nov 20.
- **AI** (prompts v1): Claude Code headless, no tools; vet / watch / pick as in PLAN.md; at most 3 new AI PICKS buys a
  week; quick sells (held under 5 trading days) need confidence >= 0.8.
