# Decisions

Every change to the screen rules, the portfolio limits or the AI prompts goes here, with the date and the reason.
A change to the screen rules voids the backtest pass until it is re-run.

## 2026-12-05: prompts version 2 (the owner approved all three changes after the AI replay)

Each change has a reason fixed before any new result: they answer the replay's failures, and they are judged only on
the paper run from now on, never on the Jul-Dec 2026 months they came from.

- **The AI reads what filings say.** Every company in a vet, watch or decide briefing now carries the opening text of
  its latest quarterly results release (8-K item 2.02, up to 120 days old, about 3,000 characters, which covers the
  headline numbers, the one-offs and the outlook) and of up to two other recent 8-Ks (about 1,500 each), quoted
  inside the untrusted-data block. Before, it saw only that a filing existed. Case: META, sold on 21 Aug for a margin
  drop "whose cause is not in the briefing"; its release said the drop was $2.4 billion of legal charges and $1.2
  billion of severance, both one-off.
- **Exit triggers are warnings, not orders.** The watch and decide answers carry `cause_known`; code acts on an AI
  sell only when it is true, and otherwise keeps the stock with a note. New triggers must leave room for a normal
  quarter. Case: CPAY, ICE and META were sold on triggers set a few points under the latest figures, then rose 10%
  to 14% while the S&P 500 fell 3.5%. Stops (-20%) and the other rules are unchanged.
- **Monthly self-review.** On the first evening of a month, each AI portfolio with newly closed trades or vetoes gets
  them back with its own reasons and what followed, and proposes at most three general lessons (Telegram, and
  journal/lessons/<month>.md). Nothing is applied by code: a lesson enters `prompts/lessons.md` only when the owner
  approves it, as a logged prompt change like this one.
- Briefings grow (a vet of 15 names by up to about 90,000 characters), so the AI uses more of the subscription on
  review days; filing documents are fetched once and cached for 30 days.

## 2026-12-04: AI replay, Jul to Dec 2026 (journal/backtests/ai-2026h2.md)

- Claude (Opus 5.5) ran the three portfolios from 1 Jul to 3 Dec 2026, after its training data ends: 361 AI calls,
  none failed (a usage limit paused the run for about 5 hours; it waited, nothing was skipped). No headlines in the
  replay, so it is a weaker test than the live run.
- Total return in dollars: RULES +0.4%, RULES+AI +0.4%, AI PICKS -1.2%; SPY -0.6%, equal weight (RSP) +3.4%, AVLV
  +1.6%. Five months decide nothing either way.
- RULES+AI was identical to RULES: the vet approved all 20 buys, several times noting that it saw only a filing's
  8-K item tags, not what it said, and the watch job sold nothing. The live first build (27 Nov, with headlines) also
  approved all 10. As built, the veto has not yet changed anything.
- AI PICKS: 19 buys, each at a self-rated confidence of 0.55 to 0.58; of 9 closed, 3 gained, average -7.4%. Its
  thesis-broken sells did worse than holding: CPAY, ICE and META, sold on 21 Aug, rose 10% to 14% by 3 Dec while SPY
  fell 3.5%.
- Nothing is changed because of this. Open for the owner: whether the vet and watch jobs should get the text of 8-K
  filings (the press release), which they now see only as item tags. That is a prompt change: logged here, with
  prompts/VERSION bumped.

## 2026-12-04: backtest verdict on RULES (journal/backtests/rules-2012*.md)

- **RULES fails the plan's checks and gets no real money in March 2027.** With the -20% stop: 5.5% a year over
  2012-2026 against 14.1% (SPY) and 12.3% (equal weight); 5.6% in-sample, 5.5% in the holdout. Without the stop (the
  logged variant): 9.3% a year, the holdout alone 15.5% (ahead of SPY, RSP and AVLV), but 6.3% in-sample and a worst
  fall of 48.9% (limit 35%). One good five-year stretch after a bad ten is not a pass.
- The stop cost about 4 points a year over the whole run (81 stops in RULES, cash idle until the next review) and
  saved 16 points of worst fall. The owner keeps it (same day): dropping a rule right after seeing that it did worse in the past invites overfitting, and the stop is what a real-money position would carry.
- The paper portfolios keep running unchanged as the comparison for the AI portfolios. The plan's fallback for
  money, an index savings plan, is the ETF plan started today.
- Coverage: 448 of 497 index members usable in 2012, 502 of 505 by 2026; 17.8% of the companies passing the
  no-price rules had no free price history (mostly later takeovers or delistings), so early years lean optimistic.

## 2026-12-04: the ETF plan, and how the backtest runs

- **ETF plan** (`scripts/etf.py`, a fourth paper portfolio "ETF", EUR 3,000): the owner asked for signals on when
  and what to buy in ETFs for long-term holding. Funds: half each in iShares Core S&P 500 (CSPX, IE00B5BMR087) and
  Vanguard FTSE All-World accumulating (VWRA, IE00BK5BQT80), the owner's choice of two core funds. Timing was tested
  first (`python3 -m backtest.etf_plan`, journal/backtests/etf-plan.md; every month-start from June 2012, values 3
  and 5 years on): all at once beat 12 monthly buys in about 80% of starts (+5.2% on average after 3 years); monthly
  buys with a 20% reserve for dips of 10/20/30% lost to plain monthly buys in about 72% of starts (-1.4% on
  average). The dip rule was agreed beforehand to stay only if it beat plain monthly buying, so it was dropped. Of
  the two that remained the owner chose 12 monthly instalments, for a smoother start. Instalments run as a Trade
  Republic savings plan (no fee); no stop and no sell signals, since selling in a fall is what a long-term holder
  should not do.
- **Backtest method** (`backtest/`, PLAN.md Phase 3): no QuantConnect trial; the live runner itself runs day by day on
  point-in-time data (historical S&P 500 members, SEC filings, Yahoo prices). A holding whose prices stop is paid out
  at its last close after 10 sessions (the plan said -30% where a price is missing; with the last close known, a
  takeover pays about that, and -30% is used only when no price exists at all). The in-sample run (2012-2021) goes
  first and its summary is committed before the run continues into the holdout (2022 on). The screen rules (v2) were
  fixed before any backtest result was seen.
- **AI replay**: the three portfolios with Claude (Opus 5.5, as on the server) from 1 Jul 2026, after its training
  data ends, to 3 Dec 2026. It sees filings and prices but no headlines, so it is a weaker test than the live run.

## 2026-11-27: screen version 2 and a revenue fix (after the first dry run, before the first build)

The first dry run on real data ranked companies on numbers that were wrong. Both fixes came before any paper build
and before the backtest, so no result is voided.

- **Revenue** (`trader-analyst/facts.py`, listed in `.claude/skills/UPSTREAM.md`): a quarter's revenue is now the
  largest of the total-revenue concepts. The first concept tried is only part of revenue for 26 companies (REITs,
  insurers, banks): UDR showed $4M instead of $428M a quarter, a 7,720% operating margin.
- **One-off rule** (RULES_SPEC v2): net income may not exceed operating income over the latest four quarters, the
  same quarters the P/E uses (`net_minus_operating_margin_ttm`), instead of the latest quarter alone. A gain two
  quarters back passed the old check but lifted the twelve-month EPS: FIS showed a P/E of 4.2 after selling its
  Worldpay stake. 21 companies fail the new check and passed the old one, among them WDC (gains on its Sandisk
  shares), AMZN and GOOGL (gains on equity stakes).
- **Operating income above revenue** (also v2, before its first use): no quarter among those four may have an
  operating margin above 100% (`max_operating_margin_4q`). That only happens when a one-off gain is booked inside
  operating income, which the net-versus-operating check can't see: Yum Brands, Q3 2026, $2,317M operating income
  on $2,054M revenue. Of the 79 companies passing everything else, it removes Yum Brands only. A looser test
  (one quarter above twice the median) was tried and dropped: it also flags seasonal and cyclical businesses
  (Intuit's tax season, Carnival's summer, refiners).
- Not changed, but noted: the screen favours companies at a cyclical peak (in Nov 2026 the memory makers MU, SNDK and
  WDC, whose revenue roughly tripled to quintupled in a year, and the refiners). The data are correct; whether the
  rules should guard against this is for the backtest to show, not a guess now.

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
