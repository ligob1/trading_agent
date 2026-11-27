"""The track record: every Telegram recommendation and what became of it, in journal/signals.db (SQLite).

Signals are written by the same code that sends them, so nothing sent can be missing. IDs (S-0001...) are shown in
the messages, so you can ask about any of them with /signal S-0001.
"""

import json
import os
import sqlite3
import urllib.parse
import weakref

from . import paths

COLUMNS = (
    ("id", "TEXT PRIMARY KEY"), ("created_at", "TEXT"), ("portfolio", "TEXT"), ("trigger", "TEXT"),
    ("action", "TEXT"), ("ticker", "TEXT"), ("isin", "TEXT"), ("name", "TEXT"),
    ("amount_usd", "REAL"), ("amount_eur", "REAL"), ("qty", "REAL"), ("price_at_signal", "REAL"),
    ("stop_price", "REAL"), ("conditions", "TEXT"), ("reasons", "TEXT"), ("sources", "TEXT"),
    ("ai_confidence", "REAL"), ("status", "TEXT"), ("fill_date", "TEXT"), ("fill_price", "REAL"),
    ("fill_qty", "REAL"), ("fee_usd", "REAL"), ("message_ids", "TEXT"), ("closes", "TEXT"), ("note", "TEXT"),
)
JSON_FIELDS = ("conditions", "sources", "message_ids")
ACTIONS = ("BUY", "SELL", "SELL_ALL", "HOLD_NOTE", "VETO")


class Ledger:
    def __init__(self, path=None, readonly=False):
        """readonly=True (the dashboard): the file must exist and can't be created or changed through this object."""
        self.path = path or os.path.join(paths.JOURNAL, "signals.db")
        if readonly:
            self.db = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(self.path)), uri=True)
        else:
            folder = os.path.dirname(self.path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self._finalizer = weakref.finalize(self, self.db.close)  # closed even if close() is never called
        if not readonly:
            self.db.execute("CREATE TABLE IF NOT EXISTS signals (%s)" % ", ".join("%s %s" % c for c in COLUMNS))
            self.db.execute("CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER)")
            self.db.commit()

    def close(self):
        self._finalizer()

    def _next_id(self):
        row = self.db.execute("SELECT value FROM counters WHERE name = 'signal'").fetchone()
        n = (row["value"] if row else 0) + 1
        self.db.execute("INSERT OR REPLACE INTO counters (name, value) VALUES ('signal', ?)", (n,))
        return "S-%04d" % n

    def add(self, **fields):
        """Insert a signal; returns its id."""
        if fields.get("action") not in ACTIONS:
            raise ValueError("unknown action %r" % fields.get("action"))
        names = {c for c, _ in COLUMNS}
        unknown = set(fields) - names
        if unknown:
            raise ValueError("unknown signal fields: %s" % ", ".join(sorted(unknown)))
        sid = self._next_id()
        row = dict(fields, id=sid)
        for k in JSON_FIELDS:
            if k in row and not isinstance(row[k], str):
                row[k] = json.dumps(row[k])
        cols = sorted(row)
        self.db.execute("INSERT INTO signals (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                        [row[c] for c in cols])
        self.db.commit()
        return sid

    def update(self, sid, **fields):
        for k in JSON_FIELDS:
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        if not fields:
            return
        cols = sorted(fields)
        cur = self.db.execute("UPDATE signals SET %s WHERE id = ?" % ", ".join("%s = ?" % c for c in cols),
                              [fields[c] for c in cols] + [sid])
        if cur.rowcount != 1:
            raise KeyError(sid)
        self.db.commit()

    def record_fill(self, sid, date, price, qty, fee_usd):
        self.update(sid, status="filled", fill_date=date, fill_price=round(price, 4), fill_qty=round(qty, 6),
                    fee_usd=round(fee_usd, 4))

    def get(self, sid):
        row = self.db.execute("SELECT * FROM signals WHERE id = ?", (sid.upper(),)).fetchone()
        return _decode(row) if row else None

    def find(self, portfolio=None, action=None, status=None, ticker=None):
        q, args = "SELECT * FROM signals WHERE 1=1", []
        for col, val in (("portfolio", portfolio), ("action", action), ("status", status), ("ticker", ticker)):
            if val is not None:
                q += " AND %s = ?" % col
                args.append(val)
        return [_decode(r) for r in self.db.execute(q + " ORDER BY id", args).fetchall()]

    def last(self, n=10):
        rows = self.db.execute("SELECT * FROM signals ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [_decode(r) for r in rows]


def _decode(row):
    d = dict(row)
    for k in JSON_FIELDS:
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d
