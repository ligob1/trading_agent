"""Prices from Yahoo's chart endpoint, with stooq as a fallback for latest quotes.

history() returns daily bars (dates in New York time) plus split and dividend events. Yahoo's close is
split-adjusted, adjclose is split- and dividend-adjusted. quote() reuses the pack's trader-alerts parsers.
"""

import datetime as dt
import json

from . import net, nyse_calendar, pack

CHART_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?period1=%d&period2=%d&interval=1d"
             "&events=div%%2Csplit&includeAdjustedClose=true")


class PriceError(Exception):
    pass


EXCHANGE_SUFFIXES = (".L",)  # London listings (the ETF plan's funds) keep their dot


def yahoo_symbol(ticker):
    """Yahoo's spelling: share classes take a hyphen (BRK.B -> BRK-B); exchange suffixes stay (CSPX.L)."""
    t = ticker.strip().upper()
    if t.endswith(EXCHANGE_SUFFIXES):
        return t
    return t.replace(".", "-")


def _ny_date(ts):
    utc = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).replace(tzinfo=None)
    return nyse_calendar.to_new_york(utc).date().isoformat()


def _epoch(d):
    """Unix seconds at 00:00 UTC of date d."""
    return int((dt.datetime(d.year, d.month, d.day) - dt.datetime(1970, 1, 1)).total_seconds())


def parse_chart(payload, symbol):
    """{"symbol", "currency", "bars": [{date, open, high, low, close, adjclose, volume}],
    "splits": [(date, ratio)], "dividends": [(date, amount)]} from a chart response (text or dict)."""
    try:
        data = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
        result = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise PriceError("Yahoo returned something unexpected for %s" % symbol)
    if not result:
        err = (data.get("chart") or {}).get("error") or {}
        raise PriceError("Yahoo has no data for %s: %s" % (symbol, err.get("description", "unknown ticker")))
    res = result[0]
    stamps = res.get("timestamp") or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    adj = ((res.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose")

    def col(name):
        values = quote.get(name) or []
        return values + [None] * (len(stamps) - len(values))

    opens, highs, lows, closes, vols = col("open"), col("high"), col("low"), col("close"), col("volume")
    bars = []
    for i, ts in enumerate(stamps):
        c = closes[i]
        if c is None:
            continue
        bars.append({"date": _ny_date(ts), "open": opens[i] if opens[i] is not None else c,
                     "high": highs[i] if highs[i] is not None else c, "low": lows[i] if lows[i] is not None else c,
                     "close": c, "adjclose": (adj[i] if adj and i < len(adj) and adj[i] is not None else c),
                     "volume": vols[i] or 0})
    events = res.get("events") or {}
    splits, dividends = [], []
    for e in (events.get("splits") or {}).values():
        num, den = e.get("numerator"), e.get("denominator")
        if not num or not den:
            try:
                num, den = (float(x) for x in str(e.get("splitRatio", "")).split(":"))
            except ValueError:
                continue
        splits.append((_ny_date(e["date"]), float(num) / float(den)))
    for e in (events.get("dividends") or {}).values():
        dividends.append((_ny_date(e["date"]), float(e.get("amount") or 0)))
    return {"symbol": symbol, "currency": (res.get("meta") or {}).get("currency"), "bars": bars,
            "splits": sorted(splits), "dividends": sorted(dividends)}


def history(web, ticker, start, end, ttl=None):
    """Daily bars for start..end (dates). Past ranges can be cached for good with ttl=float('inf')."""
    sym = yahoo_symbol(ticker)
    url = CHART_URL % (sym, _epoch(start), _epoch(end + dt.timedelta(days=1)))
    return parse_chart(web.get_text(url, ttl), sym)


def quote(web, ticker, ttl=900):
    """Latest quote {price, time (UTC ISO), prev_close, open, high, low, source}: Yahoo, else stooq."""
    alerts = pack.alerts()
    sym = yahoo_symbol(ticker)
    errors = []
    try:
        return alerts.parse_yahoo(web.get_text(alerts.yahoo_url(sym), ttl), sym)
    except (alerts.AlertError, net.HttpError) as e:
        errors.append(str(e))
    try:
        return alerts.parse_stooq(web.get_text(alerts.stooq_url(sym), ttl), sym)
    except (alerts.AlertError, net.HttpError) as e:
        errors.append(str(e))
    raise PriceError("no price for %s: %s" % (ticker, " / ".join(errors)))


def quotes(web, tickers, ttl=900):
    """({ticker: quote}, [errors]) for many tickers (one request each, paced by net.Http)."""
    out, errors = {}, []
    for t in tickers:
        try:
            out[t] = quote(web, t, ttl)
        except PriceError as e:
            errors.append(str(e))
    return out, errors


def eur_per_usd(web, ttl=3600):
    """How many euros one dollar buys now (Yahoo EURUSD=X is dollars per euro)."""
    q = quote(web, "EURUSD=X", ttl)
    if not q.get("price"):
        raise PriceError("no EUR/USD rate")
    return 1.0 / float(q["price"])
