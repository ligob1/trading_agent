"""Where everything lives. Paths hang off the repo, so the code runs the same on the Mac and on the VPS."""

import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = os.path.join(REPO, ".claude", "skills")
PROMPTS = os.path.join(REPO, "prompts")
TRADER = os.environ.get("TRADER_DATA") or os.path.join(REPO, "trader")
JOURNAL = os.environ.get("TRADER_JOURNAL") or os.path.join(REPO, "journal")
CACHE = os.path.join(TRADER, "cache")
BRIEFINGS = os.path.join(TRADER, "briefings")
LOGS = os.path.join(TRADER, "logs")
STATE = os.path.join(TRADER, "state")
SECRETS = os.environ.get("TRADER_SECRETS") or os.path.join(
    os.path.expanduser("~"), ".config", "trader", "secrets.env")

PORTFOLIOS = ("rules", "rules_ai", "ai_picks", "etf")
LABELS = {"rules": "RULES", "rules_ai": "RULES+AI", "ai_picks": "AI PICKS", "etf": "ETF"}


def portfolio_dir(name):
    if name not in PORTFOLIOS:
        raise ValueError("unknown portfolio %r (expected one of %s)" % (name, ", ".join(PORTFOLIOS)))
    return os.path.join(TRADER, name)


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def use_root(trader, journal=None):
    """Point every data path at another folder (tests, or a second data set). Secrets are not affected."""
    global TRADER, JOURNAL, CACHE, BRIEFINGS, LOGS, STATE
    TRADER = trader
    JOURNAL = journal or os.path.join(trader, "journal")
    CACHE = os.path.join(TRADER, "cache")
    BRIEFINGS = os.path.join(TRADER, "briefings")
    LOGS = os.path.join(TRADER, "logs")
    STATE = os.path.join(TRADER, "state")
