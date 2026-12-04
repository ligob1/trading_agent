"""A read-only web dashboard: the paper portfolios, open positions with their stops, every signal with its
result, and the latest screen.

    python3 -m scripts.web --serve --open    # what cron keeps running: no password (the owner's choice)
    python3 -m scripts.web --serve           # with a password instead, set once with --set-password
    python3 -m scripts.web --snapshot        # refresh prices and results now (the evening run does it daily)

The server only reads files: it makes no network requests, can't place or change anything, opens the ledger
read-only and listens on 127.0.0.1 only. Caddy terminates HTTPS and forwards here. With --open anyone who has the
address can view the pages (search engines are asked not to index them); without it the password is checked here
(salted PBKDF2-SHA256 in the secrets file), with a lockout after repeated failures from one address. Prices and trade
results come from trader/state/dashboard.json, written by the evening run; new signals show as soon as the ledger
has them.
"""

import argparse
import base64
import binascii
import datetime as dt
import getpass
import hashlib
import hmac
import html
import http.server
import math
import os
import secrets as random_source
import sys
import time
import traceback
import urllib.parse

from . import book as bookmod
from . import config, etf, nyse_calendar, paths, report, screen_run, secretstore, signals, track, universe

HOST = "127.0.0.1"
PORT = int(os.environ.get("TRADER_WEB_PORT", "8765"))
SITE = "https://trader.91-98-68-131.sslip.io"
PASSWORD_KEY = "WEB_PASSWORD_HASH"
ITERATIONS = 200000
MIN_PASSWORD = 12
LOCK_AFTER = 10            # failed logins from one address within LOCK_WINDOW seconds lock that address out
LOCK_WINDOW = 15 * 60
REMEMBER = 12 * 3600       # a checked login is trusted this long (browsers resend it with every request)

# colours follow the entity: the ETF plan, added later, takes the palette's fifth slot and nobody else changes colour
SERIES = (("rules", "RULES"), ("rules_ai", "RULES+AI"), ("ai_picks", "AI PICKS"), ("spy", "S&P 500"), ("etf", "ETF"))
ROLES = {"rules": "The screen alone, the silent control (no messages).",
         "rules_ai": "The screen's picks, each checked by the AI; the AI watches the holdings.",
         "ai_picks": "The AI's own picks from the S&P 500.",
         "etf": "Two index funds (S&P 500, All-World), bought in 12 monthly instalments, then held."}

E = html.escape


def _log(msg):
    sys.stderr.write("%s %s\n" % (nyse_calendar.utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"), msg))
    sys.stderr.flush()


# ---------------------------------------------------------------- password and lockout

def hash_password(password, salt=None, iterations=ITERATIONS):
    salt = salt or random_source.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, salt.hex(), digest.hex())


def check_password(password, stored):
    try:
        algo, iterations, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def _basic_password(header):
    if not header or not header.startswith("Basic "):
        return None
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return raw.split(":", 1)[1] if ":" in raw else None


class Gate:
    """HTTP Basic auth against the stored hash. Any user name works; the password is the secret. The hash is re-read
    when the secrets file changes, so a new password needs no restart (and logs everyone out)."""

    def __init__(self, secrets_path=None, clock=time.time, sleep=time.sleep):
        self.secrets_path = secrets_path or paths.SECRETS
        self.clock, self.sleep = clock, sleep
        self.failures = {}   # address -> [times of failed logins]
        self.trusted = {}    # sha256 of an accepted Authorization header -> when it was checked
        self._stored, self._mtime = None, None

    def stored(self):
        try:
            mtime = os.path.getmtime(self.secrets_path)
        except OSError:
            return None
        if mtime != self._mtime:
            try:
                self._stored = secretstore.load(self.secrets_path).get(PASSWORD_KEY) or None
            except secretstore.SecretsError as e:  # e.g. readable by others: fail closed
                _log("secrets: %s" % e)
                self._stored = None
            self._mtime = mtime
            self.trusted.clear()
        return self._stored

    def check(self, header, address):
        """'ok', 'unauthorized', 'locked' or 'no_password'."""
        stored = self.stored()
        if not stored:
            return "no_password"
        now = self.clock()
        self.failures = {a: r for a, r in ((a, [t for t in ts if now - t < LOCK_WINDOW])
                                           for a, ts in self.failures.items()) if r}
        mine = self.failures.get(address, [])
        if len(mine) >= LOCK_AFTER:
            return "locked"
        key = hashlib.sha256((header or "").encode("utf-8")).hexdigest()
        if header and key in self.trusted and now - self.trusted[key] < REMEMBER:
            return "ok"
        password = _basic_password(header)
        if password is not None and check_password(password, stored):
            if len(self.trusted) > 100:
                self.trusted.clear()
            self.trusted[key] = now
            self.failures.pop(address, None)
            return "ok"
        if header:  # a browser's first request carries no password; that isn't a failed login
            self.failures[address] = mine + [now]
            self.sleep(1.0)
        return "unauthorized"


class OpenGate:
    """--open: no password; anyone with the address can view the read-only pages."""

    def check(self, header, address):
        return "ok"


def set_password(getpass_fn=getpass.getpass, out=print, path=None):
    pw = getpass_fn("Dashboard password (at least %d characters, typed hidden): " % MIN_PASSWORD)
    if len(pw) < MIN_PASSWORD:
        out("Too short: use at least %d characters. Nothing changed." % MIN_PASSWORD)
        return 1
    if getpass_fn("The same again: ") != pw:
        out("The two didn't match. Nothing changed.")
        return 1
    values = secretstore.load(path)
    values[PASSWORD_KEY] = hash_password(pw)
    secretstore.save(values, path)
    out("Saved. Open %s and log in with the user name trader and this password." % SITE)
    return 0


# ---------------------------------------------------------------- the data behind the pages

def snapshot_path():
    return os.path.join(paths.STATE, "dashboard.json")


def write_snapshot(ledger, books, closes, rate, price_on, day, now_utc):
    """What the pages can't work out from files alone: the latest closes and each buy's result so far."""
    held = set()
    for b in books.values():
        held |= set(b.holdings())
    outcomes = report.buy_outcomes(ledger, price_on)
    shadow = report.veto_shadow(ledger, price_on, outcomes)
    data = {"generated_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "day": day.isoformat(), "eur_per_usd": rate,
            "closes": {t: closes[t] for t in sorted(held | {"SPY"}) if closes.get(t)},
            "outcomes": outcomes, "veto_shadow": list(shadow) if shadow else None}
    config.write_json(snapshot_path(), data)
    return data


def snapshot_now():
    """--snapshot: the same numbers as the evening run, fetched now (quotes and Yahoo history, cached)."""
    from . import net, notify_telegram, runner
    secrets = secretstore.load(required=(secretstore.SEC_UA,))
    ledger = track.Ledger()
    deps = runner.Deps(net.Http(sec_user_agent=secrets[secretstore.SEC_UA]), notify_telegram.DryRun(), ledger,
                       nyse_calendar.utc_now())
    books, closes, rate, price_on = runner.command_context(deps)
    spy = price_on("SPY", None)
    if spy:
        closes = dict(closes, SPY=spy)
    day = nyse_calendar.to_new_york(deps.now_utc).date()
    return write_snapshot(ledger, books, closes, rate, price_on, day, deps.now_utc)


class Data:
    """Everything a page shows, read from disk for each request."""

    def __init__(self):
        self.books = {}
        for n in paths.PORTFOLIOS:
            try:
                self.books[n] = bookmod.Book(n)
            except (bookmod.BookError, OSError, ValueError):
                pass
        self.snapshot = config.read_json(snapshot_path(), {}) or {}
        db = os.path.join(paths.JOURNAL, "signals.db")
        self.ledger = track.Ledger(db, readonly=True) if os.path.isfile(db) else None
        self.values = report.read_values()
        self.screen = screen_run.latest()
        self.state = config.read_json(os.path.join(paths.STATE, "runner.json"), {}) or {}
        try:
            self.info = {u["ticker"]: u for u in universe.load()}
            self.info.update(etf.INFO)
        except (universe.UniverseError, OSError):
            self.info = {}
        self.outcomes = {o["id"]: o for o in self.snapshot.get("outcomes") or []}

    @property
    def rate(self):
        if self.snapshot.get("eur_per_usd"):
            return float(self.snapshot["eur_per_usd"])
        rows = [r for r in self.values if report._f(r.get("eur_per_usd"))]
        return report._f(rows[-1]["eur_per_usd"]) if rows else None

    def signals(self):
        return list(reversed(self.ledger.find())) if self.ledger else []

    def name(self, ticker, fallback=None):
        return (self.info.get(ticker) or {}).get("name") or fallback or ticker


# ---------------------------------------------------------------- formatting

def _num(x):
    return report._f(x)


def money(x, cur="€"):
    if _num(x) is None:
        return "–"
    return signals.eur(x) if cur == "€" else signals.usd(x)


def pct(x, signed=True):
    if _num(x) is None:
        return "–"
    return ("%+.1f%%" if signed else "%.1f%%") % float(x)


def tone(x):
    x = _num(x)
    return "" if x is None or abs(x) < 0.05 else (" up" if x > 0 else " down")


def short_date(iso):
    d = dt.date.fromisoformat(iso[:10])
    return "%d %s" % (d.day, d.strftime("%b"))


def berlin(iso_utc):
    try:
        t = dt.datetime.strptime(iso_utc[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return None
    b = nyse_calendar.to_berlin(t)
    return "%s, %s Berlin" % (signals.day_label(b.date()), b.strftime("%H:%M"))


def stock_cell(ticker, name):
    """The ticker, then the name cut to fit (the full name shows on hover)."""
    return '<td class="stock">%s <span class="name" title="%s">%s</span></td>' % (E(ticker or ""), E(name or ""),
                                                                                  E(name or ""))


def safe_link(url, text=None):
    url = str(url or "")
    if not url.lower().startswith(("https://", "http://")):
        return E(text or url)
    return '<a href="%s" rel="noopener noreferrer">%s</a>' % (E(url, quote=True), E(text or url))


# ---------------------------------------------------------------- the chart

def return_series(values):
    """{key: [(date, % since the start)]} for the portfolios and the S&P 500, from values.csv rows."""
    out = {}
    for n in paths.PORTFOLIOS:
        rows = [r for r in values if r["portfolio"] == n and _num(r["value_usd"])]
        if rows:
            base = _num(rows[0]["value_usd"])
            out[n] = [(r["date"], 100.0 * (_num(r["value_usd"]) / base - 1)) for r in rows]
    first = next((n for n in paths.PORTFOLIOS if n in out), None)
    spy = [r for r in values if r["portfolio"] == first and _num(r["spy_close"])]
    if spy:
        base = _num(spy[0]["spy_close"])
        out["spy"] = [(r["date"], 100.0 * (_num(r["spy_close"]) / base - 1)) for r in spy]
    return out


def nice_ticks(lo, hi, count=4):
    span = (hi - lo) or 1.0
    raw = span / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw - 1e-12)
    start, end = math.floor(lo / step) * step, math.ceil(hi / step) * step
    if end - start < step / 2:  # a flat line (all cash): put it in the middle, not on an edge
        start, end = start - step, end + step
    return [round(start + i * step, 6) for i in range(int(round((end - start) / step)) + 1)]


def _tick_label(v):
    if abs(v) < 1e-9:
        return "0%"
    return ("%+.2f" % v).rstrip("0").rstrip(".") + "%"


def _svg(series, dates, width, height, compact):
    left, right, top, bottom = (40, 12, 12, 26) if compact else (48, 132, 14, 28)
    pw, ph = width - left - right, height - top - bottom
    vals = [v for pts in series.values() for _, v in pts] + [0.0]
    ticks = nice_ticks(min(vals), max(vals))
    lo, hi = ticks[0], ticks[-1]
    n = len(dates)
    idx = {d: i for i, d in enumerate(dates)}

    def x(i):
        return left + pw * i / (n - 1)

    def y(v):
        return top + ph * (hi - v) / ((hi - lo) or 1.0)

    out = ['<svg class="chart %s" viewBox="0 0 %d %d" role="img" aria-label="Return since the start, in percent, '
           'for each portfolio and the S&amp;P 500">' % ("narrow" if compact else "wide", width, height)]
    for t in ticks:
        out.append('<line class="%s" x1="%d" x2="%d" y1="%.1f" y2="%.1f"/>'
                   % ("base" if abs(t) < 1e-9 else "grid", left, left + pw, y(t), y(t)))
        out.append('<text class="tick" x="%d" y="%.1f" text-anchor="end" dy="0.32em">%s</text>'
                   % (left - 8, y(t), _tick_label(t)))
    shown = sorted({int(round(i * (n - 1) / (2 if compact else 5))) for i in range(3 if compact else 6)}) \
        if n > (3 if compact else 6) else range(n)
    for i in shown:
        anchor = "start" if i == 0 else ("end" if i == n - 1 else "middle")
        out.append('<text class="tick" x="%.1f" y="%d" text-anchor="%s">%s</text>'
                   % (x(i), height - 8, anchor, short_date(dates[i])))
    for k, (key, _) in enumerate(SERIES):
        pts = series.get(key)
        if pts:
            path = " ".join("%s%.1f,%.1f" % ("M" if j == 0 else "L", x(idx[d]), y(v)) for j, (d, v) in enumerate(pts))
            out.append('<path class="line s%d" d="%s"/>' % (k + 1, path))
    ends = [(k, label, series[key][-1]) for k, (key, label) in enumerate(SERIES) if series.get(key)]
    end_ys = sorted(y(v) for _, _, (_, v) in ends)
    labels = not compact and all(b - a >= 15 for a, b in zip(end_ys, end_ys[1:]))  # never stacked or nudged
    for k, label, (d, v) in ends:
        out.append('<circle class="dot s%d" cx="%.1f" cy="%.1f" r="4"/>' % (k + 1, x(idx[d]), y(v)))
        if labels:
            out.append('<text class="end" x="%.1f" y="%.1f" dy="0.32em">%s <tspan class="muted">%s</tspan></text>'
                       % (x(idx[d]) + 10, y(v), pct(v), E(label)))
    half = pw / (2.0 * (n - 1))
    for i, d in enumerate(dates):
        x0, x1 = max(left, x(i) - half), min(left + pw, x(i) + half)
        readout = " · ".join("%s %s" % (pct(dict(series[key]).get(d)), label)
                             for key, label in SERIES if series.get(key) and d in dict(series[key]))
        out.append('<g class="col"><rect x="%.1f" y="%d" width="%.1f" height="%d"/>'
                   '<line class="hair" x1="%.1f" x2="%.1f" y1="%d" y2="%d"/><title>%s: %s</title></g>'
                   % (x0, top, x1 - x0, ph, x(i), x(i), top, top + ph, signals.day_label(d), E(readout)))
    out.append("</svg>")
    return "".join(out)


def chart(values):
    series = return_series(values)
    dates = sorted({d for pts in series.values() for d, _ in pts})
    if len(dates) < 2:
        return '<p class="muted">The chart starts after the second evening run.</p>'
    legend = "".join('<li><span class="key s%d"></span>%s</li>' % (k + 1, E(label))
                     for k, (key, label) in enumerate(SERIES) if series.get(key))
    rows = []
    for d in reversed(dates):
        cells = "".join('<td class="num">%s</td>' % pct(dict(series.get(key) or []).get(d)) for key, _ in SERIES)
        rows.append("<tr><td>%s</td>%s</tr>" % (signals.day_label(d), cells))
    table = ('<details><summary>Table</summary><div class="scroll"><table><thead><tr><th>Day</th>%s</tr></thead>'
             '<tbody>%s</tbody></table></div></details>'
             % ("".join('<th class="num">%s</th>' % E(label) for _, label in SERIES), "".join(rows)))
    return ('<ul class="legend">%s</ul>%s%s%s'
            % (legend, _svg(series, dates, 900, 300, False), _svg(series, dates, 360, 240, True), table))


# ---------------------------------------------------------------- pages

CSS = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--base:#c2c2c2;
--border:rgba(11,11,11,.10);--wash:rgba(11,11,11,.04);--good:#006c10;--bad:#dc3c3d;--link:#1b64be;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--base:#474747;--border:rgba(255,255,255,.10);--wash:rgba(255,255,255,.05);--good:#53c556;--bad:#eb6263;
--link:#6aabf1;--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--link)}
header{background:var(--surface);border-bottom:1px solid var(--border)}
.bar{max-width:1040px;margin:0 auto;padding:10px 16px;display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center}
.brand{font-weight:600;margin-right:8px}
nav{display:flex;flex-wrap:wrap;gap:4px}
nav a{color:var(--ink2);text-decoration:none;padding:5px 10px;border-radius:6px}
nav a.on{color:var(--ink);background:var(--wash);font-weight:600}
main{max-width:1040px;margin:0 auto;padding:16px}
h1{font-size:22px;margin:8px 0 4px}
h2{font-size:17px;margin:0 0 10px}
.muted{color:var(--ink2)}
.small{font-size:13px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px;margin-top:12px}
.card,.panel{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.panel{margin-top:16px}
.card .label{font-weight:600}
.card .value{font-size:30px;font-weight:600;margin:6px 0 2px}
.up{color:var(--good)}.down{color:var(--bad)}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 8px;border-bottom:1px solid var(--grid);text-align:left;vertical-align:top}
th{font-weight:600;color:var(--ink2);font-size:13px;white-space:nowrap}
td.num,th.num{text-align:right;white-space:nowrap}
td.nowrap,td.stock{white-space:nowrap}
.name{display:inline-block;max-width:13em;overflow:hidden;text-overflow:ellipsis;vertical-align:bottom;
color:var(--ink2);font-size:13px}
dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 16px;margin:0}
dt{color:var(--ink2)}dd{margin:0}
details{margin-top:10px}summary{cursor:pointer;color:var(--ink2)}
.legend{list-style:none;display:flex;flex-wrap:wrap;gap:6px 18px;padding:0;margin:0 0 8px;color:var(--ink2);font-size:13px}
.key{display:inline-block;width:16px;height:2px;border-radius:1px;margin-right:6px;vertical-align:middle}
.key.s1{background:var(--s1)}.key.s2{background:var(--s2)}.key.s3{background:var(--s3)}.key.s4{background:var(--s4)}.key.s5{background:var(--s5)}
.chart{width:100%;height:auto;display:block}
.chart text{font:12px system-ui,-apple-system,"Segoe UI",sans-serif;fill:var(--ink2);font-variant-numeric:tabular-nums}
.chart text.end{fill:var(--ink);font-weight:600}.chart tspan.muted{fill:var(--ink2);font-weight:400}
.chart .grid{stroke:var(--grid);stroke-width:1}.chart .base{stroke:var(--base);stroke-width:1}
.chart .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.line.s1{stroke:var(--s1)}.line.s2{stroke:var(--s2)}.line.s3{stroke:var(--s3)}.line.s4{stroke:var(--s4)}.line.s5{stroke:var(--s5)}
.chart .dot{stroke:var(--surface);stroke-width:2}
.dot.s1{fill:var(--s1)}.dot.s2{fill:var(--s2)}.dot.s3{fill:var(--s3)}.dot.s4{fill:var(--s4)}.dot.s5{fill:var(--s5)}
.col rect{fill:transparent}.col .hair{stroke:var(--base);stroke-width:1;opacity:0}.col:hover .hair{opacity:1}
.chart.narrow{display:none}
@media (max-width:640px){.chart.wide{display:none}.chart.narrow{display:block}.card .value{font-size:26px}}
.chart.narrow text{font-size:13px}
footer{max-width:1040px;margin:0 auto;padding:8px 16px 28px;color:var(--ink2);font-size:13px}
"""

TABS = (("/", "Overview"), ("/positions", "Positions"), ("/signals", "Signals"), ("/screen", "Screen"))


def layout(title, active, body, data):
    snap = data.snapshot
    updated = berlin(snap.get("generated_at")) if snap.get("generated_at") else None
    nav = "".join('<a href="%s"%s>%s</a>' % (href, ' class="on"' if href == active else "", label)
                  for href, label in TABS)
    ai = "on" if data.state.get("ai_enabled") else "not switched on yet"
    done = (data.state.get("done") or {}).get("evening")
    foot = ["Paper trading: fills are simulated at the next close. Not financial advice. Read-only."]
    foot.append("Prices and results: %s." % (updated or "after the first evening run"))
    foot.append("Last evening run: %s. AI steps: %s." % (signals.day_label(done) if done else "none yet", ai))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex, nofollow"><title>%s · trading_agent</title><style>%s</style></head>'
            '<body><header><div class="bar"><span class="brand">trading_agent · paper</span><nav>%s</nav></div>'
            '</header><main>%s</main><footer>%s</footer></body></html>'
            % (E(title), CSS, nav, body, "<br>".join(E(f) for f in foot)))


def _signal_row(s, data):
    o = data.outcomes.get(s["id"]) or {}
    fill = "%s · %s" % (short_date(s["fill_date"]), money(s["fill_price"], "$")) if s.get("fill_price") else ""
    return ('<tr><td class="nowrap"><a href="/signal/%s">%s</a></td><td class="nowrap">%s</td><td>%s</td>'
            '<td>%s</td>%s<td class="num">%s</td><td>%s</td>'
            '<td class="nowrap">%s</td><td class="num%s">%s</td><td class="num%s">%s</td></tr>'
            % (E(s["id"]), E(s["id"]), short_date(s["created_at"] or "") if s.get("created_at") else "",
               E(paths.LABELS.get(s["portfolio"], s["portfolio"] or "")), E(s["action"].replace("_", " ")),
               stock_cell(s["ticker"], data.name(s["ticker"], s.get("name"))), money(s.get("amount_eur")),
               E(s.get("status") or ""), fill, tone(o.get("return_pct")), pct(o.get("return_pct")),
               tone(o.get("excess_pts")), pct(o.get("excess_pts")).replace("%", " pts") if o else "–"))


SIGNAL_HEAD = ('<thead><tr><th>Signal</th><th>Sent</th><th>Portfolio</th><th>Action</th><th>Stock</th>'
               '<th class="num">Amount</th><th>Status</th><th>Paper fill</th><th class="num">Result</th>'
               '<th class="num">vs S&amp;P 500</th></tr></thead>')


def page_overview(data):
    rets = report.portfolio_returns(data.values)
    rate = data.rate
    cards = []
    for n in paths.PORTFOLIOS:
        b = data.books.get(n)
        if b is None:
            if n == "etf":
                cards.append('<div class="card"><div class="label">%s</div><div class="muted small">%s</div>'
                             '<div class="small">Starts with the next evening run: the first instalment, then one '
                             'each month.</div></div>' % (E(paths.LABELS[n]), E(ROLES[n])))
            continue
        r = rets.get(n) or {}
        value = r.get("value_eur") or b.cfg.get("budget_eur")
        held, waiting = len(b.holdings()), len(b.pending)
        cash = money(b.cash * rate) if rate else money(b.cash, "$")
        cards.append(
            '<div class="card"><div class="label">%s</div><div class="muted small">%s</div>'
            '<div class="value">%s</div><div><span class="%s">%s</span> <span class="muted">since %s</span></div>'
            '<div class="small">S&amp;P 500 %s · <span class="%s">%s pts</span> vs the S&amp;P 500</div>'
            '<div class="muted small">%d positions · %d waiting to fill · cash %s</div></div>'
            % (E(paths.LABELS[n]), E(ROLES[n]), money(value), tone(r.get("return_pct")).strip(),
               pct(r.get("return_pct")), signals.day_label(r["start"]) if r.get("start") else "the start",
               pct(r.get("spy_pct")), tone(r.get("excess_pts")).strip(),
               ("%+.1f" % r["excess_pts"]) if r.get("excess_pts") is not None else "–", held, waiting, cash))
    outcomes = list(data.outcomes.values())
    score = []
    for n in paths.PORTFOLIOS:
        st = report._stats([o for o in outcomes if o["portfolio"] == n])
        per = ("too few to judge (%d of %d closed)" % (st["closed"], report.MIN_CLOSED)
               if st["closed"] < report.MIN_CLOSED else
               "%+.1f ± %.1f pts" % (st["excess_mean"], 2 * (st["excess_se"] or 0)))
        if n == "etf":
            per = "held for the long term: judged by its value against the S&P 500 above"
        score.append('<tr><td>%s</td><td class="num">%d</td><td class="num">%d</td><td class="num">%s</td>'
                     '<td>%s</td></tr>' % (E(paths.LABELS[n]), st["signals"], st["closed"],
                                           pct(st["win_pct"], signed=False), E(per)))
    shadow = data.snapshot.get("veto_shadow")
    shadow_note = ('<p class="small muted">AI vetoes: %d rejected stocks moved %s since the veto%s.</p>'
                   % (shadow[2], pct(shadow[0]), (", approved buys %s" % pct(shadow[1])) if shadow[1] is not None
                      else "") if shadow else "")
    latest = "".join(_signal_row(s, data) for s in data.signals()[:10])
    last = max((r["date"] for r in data.values), default=None)
    updated = ("Prices and results as of the close of %s. They update after each evening run (about 22:45 Berlin "
               "on trading days); new signals appear at once." % signals.day_label(last)) if last else \
        "Nothing yet: the first evening run fills this page."
    body = ('<h1>Paper portfolios</h1><p class="muted">Three ways of picking stocks and an ETF savings plan, side by '
            'side, each against the S&amp;P 500 over the same days.</p><p class="small muted">%s</p>'
            '<div class="cards">%s</div>'
            '<section class="panel"><h2>Return since the start</h2>%s</section>'
            '<section class="panel"><h2>Track record</h2><div class="scroll"><table><thead><tr><th>Portfolio</th>'
            '<th class="num">Buys filled</th><th class="num">Closed</th><th class="num">Win rate</th>'
            '<th>vs S&amp;P 500 per closed trade</th></tr></thead><tbody>%s</tbody></table></div>'
            '<p class="small muted">± is about two standard errors: a gap smaller than that can be luck. A verdict '
            'needs at least %d closed trades.</p>%s</section>'
            '<section class="panel"><h2>Latest signals</h2>%s</section>'
            % (E(updated), "".join(cards), chart(data.values), "".join(score), report.MIN_CLOSED, shadow_note,
               ('<div class="scroll"><table>%s<tbody>%s</tbody></table></div><p class="small"><a href="/signals">'
                'All signals</a></p>' % (SIGNAL_HEAD, latest)) if latest else '<p class="muted">No signals yet.</p>'))
    return layout("Overview", "/", body, data)


def page_positions(data):
    closes, rate = data.snapshot.get("closes") or {}, data.rate
    parts = ['<h1>Positions</h1><p class="muted">Stop levels are the prices to set as stop orders in Trade Republic. '
             'Prices are the last close the evening run saw.</p>']
    for n in paths.PORTFOLIOS:
        b = data.books.get(n)
        if b is None:
            continue
        rows = []
        for t, qty in sorted(b.holdings().items()):
            m = b.meta.get(t) or {}
            p, e, stop = _num(closes.get(t)), _num(m.get("entry_price")), _num(m.get("stop_price"))
            res = 100.0 * (p / e - 1) if p and e else None
            sid = m.get("signal_id")
            rows.append('<tr>%s<td class="num">%.4g</td>'
                        '<td class="num">%s</td><td class="num">%s</td><td class="num%s">%s</td>'
                        '<td class="num">%s%s</td><td class="nowrap">%s</td><td class="nowrap">%s</td></tr>'
                        % (stock_cell(t, data.name(t)), qty, money(e, "$"), money(p, "$"), tone(res), pct(res),
                           money(stop, "$"), (" <span class=\"muted\">≈ €%.2f</span>" % (stop * rate))
                           if stop and rate else "", short_date(m["entry_date"]) if m.get("entry_date") else "",
                           ('<a href="/signal/%s">%s</a>' % (E(sid), E(sid))) if sid else ""))
        waiting = []
        for o in b.pending:
            sid = o.get("signal_id")
            amount = money(o.get("notional"), "$") if o.get("notional") else "%s shares" % E(str(o.get("qty", "")))
            waiting.append('<li>%s %s %s, at the close of %s%s</li>'
                           % (E(str(o.get("side", "")).upper()), E(o.get("symbol", "")), amount,
                              signals.day_label(o["fill_on"]) if o.get("fill_on") else "the next session",
                              (' · <a href="/signal/%s">%s</a>' % (E(sid), E(sid))) if sid else ""))
        table = ('<div class="scroll"><table><thead><tr><th>Stock</th><th class="num">Shares</th>'
                 '<th class="num">Entry</th><th class="num">Last close</th><th class="num">Result</th>'
                 '<th class="num">Stop</th><th>Since</th><th>Signal</th></tr></thead><tbody>%s</tbody></table></div>'
                 % "".join(rows)) if rows else '<p class="muted">No open positions.</p>'
        parts.append('<section class="panel"><h2>%s</h2>%s%s</section>'
                     % (E(paths.LABELS[n]), table,
                        ('<p class="small"><b>Waiting to fill</b></p><ul class="small">%s</ul>' % "".join(waiting))
                        if waiting else ""))
    return layout("Positions", "/positions", "".join(parts), data)


def page_signals(data):
    rows = data.signals()
    body = ('<h1>Signals</h1><p class="muted">Every recommendation, newest first, with its paper fill and how it has '
            'done against the S&amp;P 500 over the same days (after fees).</p><section class="panel">%s</section>'
            % (('<div class="scroll"><table>%s<tbody>%s</tbody></table></div>'
                % (SIGNAL_HEAD, "".join(_signal_row(s, data) for s in rows))) if rows
               else '<p class="muted">No signals yet.</p>'))
    return layout("Signals", "/signals", body, data)


def page_signal(data, sid):
    s = data.ledger.get(sid) if data.ledger else None
    if not s:
        return None
    o = data.outcomes.get(s["id"])
    items = [("Portfolio", E(paths.LABELS.get(s["portfolio"], s["portfolio"] or ""))),
             ("Action", E((s["action"] or "").replace("_", " "))),
             ("Stock", "%s · %s · %s" % (E(data.name(s["ticker"], s.get("name"))), E(s["ticker"] or ""),
                                         E(s.get("isin") or "no ISIN"))),
             ("Sent", E(berlin(s.get("created_at")) or (s.get("created_at") or ""))),
             ("Trigger", E((s.get("trigger") or "").replace("_", " ")))]
    if s.get("amount_eur") or s.get("amount_usd"):
        items.append(("Amount", "%s (%s)" % (money(s.get("amount_eur")), money(s.get("amount_usd"), "$"))))
    if s.get("price_at_signal"):
        items.append(("Price when sent", money(s["price_at_signal"], "$")))
    if s.get("stop_price"):
        items.append(("Stop", money(s["stop_price"], "$")))
    items.append(("Status", E(s.get("status") or "")))
    if s.get("fill_price"):
        items.append(("Paper fill", "%s at %s, %.4g shares, fee %s" % (
            signals.day_label(s["fill_date"]), money(s["fill_price"], "$"), s.get("fill_qty") or 0,
            money(s.get("fee_usd") or 0, "$"))))
    if s.get("closes"):
        items.append(("Closes", '<a href="/signal/%s">%s</a>' % (E(s["closes"]), E(s["closes"]))))
    if s.get("ai_confidence") is not None:
        items.append(("AI confidence", "%.0f%%" % (100 * float(s["ai_confidence"]))))
    if s.get("reasons"):
        items.append(("Why", E(s["reasons"])))
    if s.get("conditions"):
        items.append(("Sell if", "<ul>%s</ul>" % "".join("<li>%s</li>" % E(c) for c in s["conditions"])))
    if o:
        items.append(("Result", '<span class="%s">%s</span>%s · S&amp;P 500 over the same days %s'
                      % (tone(o["return_pct"]).strip(), pct(o["return_pct"]), " (still open)" if o["open"] else "",
                         pct(o.get("spy_pct")))))
        if o.get("exit_reason"):
            items.append(("Exit", E(o["exit_reason"])))
    if s.get("sources"):
        items.append(("Sources", "<br>".join(safe_link(u) for u in s["sources"])))
    if s.get("note"):
        items.append(("Note", E(s["note"])))
    items.append(("Telegram", "sent" if s.get("message_ids") else ("not sent (RULES is silent)"
                                                                     if s["portfolio"] == "rules" else "not sent")))
    body = ('<h1>Signal %s</h1><section class="panel"><dl>%s</dl></section><p class="small"><a href="/signals">'
            'All signals</a></p>' % (E(s["id"]), "".join("<dt>%s</dt><dd>%s</dd>" % (k, v) for k, v in items)))
    return layout("Signal %s" % s["id"], "/signals", body, data)


def page_screen(data):
    sc = data.screen
    if not sc:
        return layout("Screen", "/screen", '<h1>Screen</h1><p class="muted">No screen yet: the first evening run '
                                           'makes one.</p>', data)
    held = {}
    for n, b in data.books.items():
        for t in list(b.holdings()) + [o.get("symbol") for o in b.pending]:
            held.setdefault(t, set()).add(paths.LABELS[n])
    c = sc.get("counts") or {}
    rows = []
    for i, t in enumerate(sc.get("ranked") or [], 1):
        m = (sc.get("metrics") or {}).get(t) or {}
        rows.append('<tr><td class="num">%d</td>%s<td class="nowrap">%s</td>'
                    '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td><td>%s</td></tr>'
                    % (i, stock_cell(t, data.name(t)), E((data.info.get(t) or {}).get("sector") or ""),
                       ("%.1f" % m["pe"]) if _num(m.get("pe")) is not None else "–",
                       pct(m.get("operating_margin"), signed=False), pct(m.get("revenue_growth_yoy")),
                       E(", ".join(sorted(held.get(t, ())))) or '<span class="muted">–</span>'))
    notes = sc.get("notes") or []
    body = ('<h1>Screen of %s</h1><p class="muted">%s, version %s: %d companies, %d with usable filings, %d passed '
            'the rules that need no price, %d passed every rule. Ranked by earnings yield (counted twice), '
            'operating margin and revenue growth. The top 10 that fit the sector cap are the picks.</p>'
            '<section class="panel"><div class="scroll"><table><thead><tr><th class="num">Rank</th><th>Stock</th>'
            '<th>Sector</th><th class="num">P/E</th><th class="num">Operating margin</th>'
            '<th class="num">Revenue y/y</th><th>Held or waiting in</th></tr></thead><tbody>%s</tbody></table></div>'
            '%s</section>'
            % (signals.day_label(sc["day"]), E(sc.get("rules") or ""), E(str(sc.get("rules_version") or "")),
               c.get("universe", 0), c.get("with_filings", 0), c.get("pass_one", 0), c.get("passed", 0),
               "".join(rows), ('<details><summary>Notes (%d)</summary><ul class="small">%s</ul></details>'
                               % (len(notes), "".join("<li>%s</li>" % E(x) for x in notes))) if notes else ""))
    return layout("Screen", "/screen", body, data)


# ---------------------------------------------------------------- HTTP

HEADERS = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
                                      "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow"}
ROBOTS = b"User-agent: *\nDisallow: /\n"


def _plain(status, text, extra=None):
    headers = dict(HEADERS, **{"Content-Type": "text/plain; charset=utf-8"})
    headers.update(extra or {})
    return status, headers, (text + "\n").encode("utf-8")


def respond(method, path, auth_header, address, gate, data_factory=Data):
    """(status, headers, body bytes) for one request."""
    if method not in ("GET", "HEAD"):
        return _plain(405, "This dashboard is read-only.", {"Allow": "GET, HEAD"})
    if urllib.parse.urlsplit(path).path == "/robots.txt":
        return 200, dict(HEADERS, **{"Content-Type": "text/plain; charset=utf-8"}), ROBOTS
    verdict = gate.check(auth_header, address)
    if verdict == "no_password":
        return _plain(503, "Set a password first, on the server: python3 -m scripts.web --set-password")
    if verdict == "locked":
        return _plain(429, "Too many failed logins from your address. Try again in 15 minutes.",
                      {"Retry-After": str(LOCK_WINDOW)})
    if verdict != "ok":
        if auth_header:
            _log("failed login from %s" % address)
        return _plain(401, "Log in with the user name trader and your dashboard password.",
                      {"WWW-Authenticate": 'Basic realm="trading_agent", charset="UTF-8"'})
    route = urllib.parse.urlsplit(path).path.rstrip("/") or "/"
    try:
        data = data_factory()
        if route == "/":
            body = page_overview(data)
        elif route == "/positions":
            body = page_positions(data)
        elif route == "/signals":
            body = page_signals(data)
        elif route == "/screen":
            body = page_screen(data)
        elif route.startswith("/signal/"):
            body = page_signal(data, urllib.parse.unquote(route[len("/signal/"):]).upper())
        else:
            body = None
    except Exception:  # noqa: BLE001 (the details go to the log, never to the browser)
        _log("error on %s\n%s" % (route, traceback.format_exc()))
        return _plain(500, "Something went wrong; the details are in trader/logs/web.log.")
    if body is None:
        return _plain(404, "Not found.")
    return 200, dict(HEADERS), body.encode("utf-8")


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "trading_agent"
    sys_version = ""
    timeout = 15
    gate = None

    def _answer(self, method):
        address = self.client_address[0]
        forwarded = self.headers.get("X-Forwarded-For")
        if forwarded and address in ("127.0.0.1", "::1"):  # Caddy adds the real address last
            address = forwarded.split(",")[-1].strip()
        status, headers, body = respond(method, self.path, self.headers.get("Authorization"), address, self.gate)
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._answer("GET")

    def do_HEAD(self):
        self._answer("HEAD")

    def do_POST(self):
        self._answer("POST")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_POST

    def log_message(self, fmt, *args):  # no access log; failed logins and errors are logged by respond()
        pass


def serve(port=PORT, open_access=False):
    from . import runner
    runner.be_a_good_neighbour()
    Handler.gate = OpenGate() if open_access else Gate()
    httpd = http.server.HTTPServer((HOST, port), Handler)
    _log("dashboard on http://%s:%d (read-only, %s)" % (HOST, port, "no password" if open_access else "password"))
    httpd.serve_forever()


def main(argv=None):
    ap = argparse.ArgumentParser(description="The read-only web dashboard.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--serve", action="store_true", help="run the server on 127.0.0.1 (cron keeps it running)")
    g.add_argument("--set-password", action="store_true", help="set the dashboard password (typed hidden)")
    g.add_argument("--snapshot", action="store_true", help="refresh prices and results now")
    ap.add_argument("--open", action="store_true", help="with --serve: no password, anyone with the address can view")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)
    if a.set_password:
        return set_password()
    if a.snapshot:
        snap = snapshot_now()
        print("Snapshot saved: %d closes, %d buy results." % (len(snap["closes"]), len(snap["outcomes"])))
        return 0
    serve(a.port, a.open)
    return 0


if __name__ == "__main__":
    sys.exit(main())
