"""One paper portfolio on disk: trader/<name>/{config,portfolio,meta,pending}.json.

portfolio.json is the pack's format (cash + positions with lots), written through ticket.apply_fill().
meta.json holds per-position facts the pack doesn't track: entry date and price, stop level, the BUY signal id,
exit triggers. pending.json holds orders waiting for their paper fill.
"""

import os

from . import config, paths


class BookError(Exception):
    pass


class Book:
    def __init__(self, name, folder=None):
        self.name = name
        self.dir = folder or paths.portfolio_dir(name)
        self.cfg = config.read_json(self.path("config.json"))
        if self.cfg is None:
            raise BookError("no paper portfolio %s yet: run `python3 -m scripts.runner --init`" % name)
        self.portfolio = config.read_json(self.path("portfolio.json"), {"cash": float(self.cfg["budget"]),
                                                                       "positions": []})
        self.meta = config.read_json(self.path("meta.json"), {})
        self.pending = config.read_json(self.path("pending.json"), [])

    @classmethod
    def create(cls, name, cfg, folder=None):
        folder = folder or paths.portfolio_dir(name)
        if os.path.isfile(os.path.join(folder, "config.json")):
            raise BookError("%s already exists; refusing to overwrite it" % folder)
        config.write_json(os.path.join(folder, "config.json"), cfg)
        config.write_json(os.path.join(folder, "portfolio.json"), {"cash": float(cfg["budget"]), "positions": []})
        config.write_json(os.path.join(folder, "meta.json"), {})
        config.write_json(os.path.join(folder, "pending.json"), [])
        return cls(name, folder)

    def path(self, filename):
        return os.path.join(self.dir, filename)

    def reload_portfolio(self):
        self.portfolio = config.read_json(self.path("portfolio.json"))

    def save(self):
        config.write_json(self.path("portfolio.json"), self.portfolio)
        config.write_json(self.path("meta.json"), self.meta)
        config.write_json(self.path("pending.json"), self.pending)

    @property
    def cash(self):
        return float(self.portfolio.get("cash", 0))

    def holdings(self):
        """{ticker: shares} of open positions."""
        return {p["ticker"].upper(): float(p["shares"]) for p in self.portfolio.get("positions", [])
                if float(p.get("shares", 0)) > 1e-9}

    def value(self, prices):
        """Cash plus positions at `prices` ({ticker: price}); a missing price values the position at cost."""
        total = self.cash
        for p in self.portfolio.get("positions", []):
            t, n = p["ticker"].upper(), float(p.get("shares", 0))
            price = prices.get(t)
            total += n * price if price else sum(float(l.get("cost", 0)) for l in p.get("lots", []))
        return total

    def pending_tickers(self):
        return {o["symbol"].upper() for o in self.pending}
