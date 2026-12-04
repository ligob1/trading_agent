"""The ETF portfolio: a one-off sum put into two index funds in twelve monthly savings-plan instalments, then held.

Why this shape (journal/backtests/etf-plan.md, journal/decisions.md 2026-12-04): from every month-start since 2012,
extra buys on dips lost to plain monthly buying in about 72% of cases, so there are none. All at once did better
still (about 80% of cases); the owner chose the monthly plan for a smoother start.

- Funds: half each in iShares Core S&P 500 (CSPX, IE00B5BMR087) and Vanguard FTSE All-World accumulating (VWRA,
  IE00BK5BQT80), UCITS funds sold in Trade Republic. Prices are their London lines in dollars, so the books work like
  the stock portfolios' (dollars, shown in euros); in Trade Republic the same ISIN trades in euros.
- One instalment on the first evening, then on the first trading day of each month, until twelve are done: the cash
  left, split over the instalments left, half to each fund. As a Trade Republic savings plan they cost no fee.
- No stop, no sell signals: long-term holding. Messages only when an instalment is due.
"""

import os

from . import book as bookmod
from . import config, paths

NAME = "etf"
INSTALMENTS = 12
FUNDS = (
    {"ticker": "CSPX", "yahoo": "CSPX.L", "isin": "IE00B5BMR087", "name": "iShares Core S&P 500 UCITS ETF (Acc)",
     "cik": "fund-cspx", "sector": "Fund: US large companies", "cusip": "", "sic": "", "spy_weight": 0.0},
    {"ticker": "VWRA", "yahoo": "VWRA.L", "isin": "IE00BK5BQT80", "name": "Vanguard FTSE All-World UCITS ETF (Acc)",
     "cik": "fund-vwra", "sector": "Fund: world", "cusip": "", "sic": "", "spy_weight": 0.0},
)
INFO = {f["ticker"]: f for f in FUNDS}
SETUP_NOTE = ("In Trade Republic, a savings plan does this by itself and free of fees: %s into each fund (search the "
              "ISIN) on the 1st of the month, for 12 months in all; then just hold.")


def portfolio_config(budget_usd, budget_eur):
    cfg = config.portfolio_config(budget_usd, budget_eur)
    cfg.update(cash_buffer_pct=0, max_position_pct=60, max_order_pct=60, max_order_usd=10 * budget_usd,
               top_n=len(FUNDS), max_per_sector=len(FUNDS), stop_loss_pct=None, pe_exit=None,
               savings_plan_fee_eur=0, instalments=INSTALMENTS)
    return cfg


def exists():
    return os.path.isfile(os.path.join(paths.portfolio_dir(NAME), "config.json"))


def ensure_book(budget_eur, eur_per_usd):
    """The ETF book, created the first time (servers set up before it existed get it on their next evening)."""
    if not exists():
        bookmod.Book.create(NAME, portfolio_config(float(budget_eur) / float(eur_per_usd), budget_eur))
    return bookmod.Book(NAME)


def plan_path(book):
    return book.path("plan.json")


def plan(book):
    """{"done": instalments placed, "last": iso date of the last one}."""
    return config.read_json(plan_path(book), {"done": 0, "last": None})


def complete(book):
    return plan(book)["done"] >= int(book.cfg.get("instalments", INSTALMENTS))


def due(book, day):
    """An instalment is due on the first evening, then on the first evening of each new month, until all are done
    (a missed month-start is made up on the next evening that runs)."""
    p = plan(book)
    if complete(book) or book.pending:
        return False
    return not p["last"] or day.isoformat()[:7] > p["last"][:7]


def orders(book):
    """This evening's instalment: the cash left over the instalments left, half to each fund."""
    p = plan(book)
    total = int(book.cfg.get("instalments", INSTALMENTS))
    per_fund = book.cash / (total - p["done"]) / len(FUNDS)
    return [{"symbol": f["ticker"], "side": "buy", "notional": "%.2f" % per_fund, "type": "market",
             "time_in_force": "day", "savings_plan": True,
             "why": "savings plan, instalment %d of %d" % (p["done"] + 1, total)} for f in FUNDS]


def mark_done(book, day):
    p = plan(book)
    config.write_json(plan_path(book), {"done": p["done"] + 1, "last": day.isoformat()})
