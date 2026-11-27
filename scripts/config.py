"""Defaults, the frozen screen rules, and small JSON file helpers.

Changing RULES_SPEC or a portfolio limit is a strategy change: log it in journal/decisions.md (CLAUDE.md).
"""

import copy
import json
import os

from . import paths

RULES_SPEC = {
    "name": "Quality at a reasonable price",
    "version": 2,
    "rules": [
        {"metric": "eps_ttm", "op": ">", "value": 0},
        {"metric": "operating_margin", "op": ">=", "value": 15},
        {"metric": "net_minus_operating_margin_ttm", "op": "<=", "value": 0},
        {"metric": "max_operating_margin_4q", "op": "<=", "value": 100},
        {"metric": "revenue_growth_yoy", "op": ">=", "value": 0},
        {"metric": "data_age_days", "op": "<=", "value": 200},
        {"metric": "pe", "op": "between", "value": [4, 25]},
    ],
    "rank": [
        {"metric": "earnings_yield", "order": "desc", "weight": 2},
        {"metric": "operating_margin", "order": "desc", "weight": 1},
        {"metric": "revenue_growth_yoy", "order": "desc", "weight": 1},
    ],
    "missing": "fail",
    "top": 20,
}
PRICE_METRICS = {"pe", "earnings_yield", "price"}


def portfolio_config(budget_usd, budget_eur):
    """Limits for one paper portfolio, in the pack's config format plus this system's own keys."""
    return {
        "budget": round(float(budget_usd), 2), "budget_eur": round(float(budget_eur), 2),
        "cash_buffer_pct": 3, "max_position_pct": 15, "max_order_usd": 2000, "max_order_pct": 15,
        "min_order_usd": 110, "max_orders_per_day": 20, "rebalance_band_pct": 5, "fractional": True,
        "broker": "trade_republic", "paper": True, "blocked": [],
        "allow_options": False, "allow_margin": False, "allow_short": False, "max_price_age_hours": 96,
        "top_n": 10, "keep_rank": 20, "max_per_sector": 3,
        "stop_loss_pct": 20, "pe_exit": 30,
        "fee_per_order_eur": 1, "slippage_bps": 10, "dividend_withholding_pct": 15,
        "ai_min_hold_days": 5, "ai_max_new_per_week": 3,
    }


def pass_one(spec):
    """The screen without price-based rules (run before prices are fetched)."""
    s = copy.deepcopy(spec)
    s["rules"] = [r for r in s["rules"] if r["metric"] not in PRICE_METRICS]
    return s


def rules_path():
    return os.path.join(paths.TRADER, "rules.json")


def load_rules():
    """trader/rules.json: written from RULES_SPEC the first time, and again whenever RULES_SPEC has a higher version
    (each version is explained in journal/decisions.md), so the server always screens with the rules in the code."""
    from . import pack
    path = rules_path()
    current = read_json(path)
    if not isinstance(current, dict) or (current.get("version") or 0) < RULES_SPEC["version"]:
        write_json(path, RULES_SPEC)
    return pack.screen().load_rules(path)


def read_json(path, default=None):
    if not os.path.isfile(path):
        return copy.deepcopy(default)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, data):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return path
