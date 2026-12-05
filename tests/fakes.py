"""Fake SEC filings and Yahoo prices for end-to-end tests (no network)."""

import datetime as dt
import json

from scripts import net

QUARTERS = [("2024-10-01", "2024-12-31"), ("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"),
            ("2025-07-01", "2025-09-30"), ("2025-10-01", "2025-12-31"), ("2026-01-01", "2026-03-31"),
            ("2026-04-01", "2026-06-30"), ("2026-07-01", "2026-09-30")]


def company_facts(cik, name, growth_pct, op_margin_pct, net_margin_pct, eps_q, base_revenue=1000.0):
    """Eight quarters of 10-Q facts, each filed 35 days after the quarter ends."""
    rev, oi, ni, eps = [], [], [], []
    for i, (start, end) in enumerate(QUARTERS):
        filed = (dt.date.fromisoformat(end) + dt.timedelta(days=35)).isoformat()
        r = base_revenue * (1 + growth_pct / 100.0) ** (i // 4)
        base = {"start": start, "end": end, "filed": filed, "form": "10-Q", "fy": 2026, "fp": "Q%d" % (i % 4 + 1),
                "accn": "%s-%d" % (cik, i)}
        rev.append(dict(base, val=r))
        oi.append(dict(base, val=r * op_margin_pct / 100.0))
        ni.append(dict(base, val=r * net_margin_pct / 100.0))
        eps.append(dict(base, val=eps_q))
    return {"cik": int(cik), "entityName": name, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": rev}}, "OperatingIncomeLoss": {"units": {"USD": oi}},
        "NetIncomeLoss": {"units": {"USD": ni}}, "EarningsPerShareDiluted": {"units": {"USD/shares": eps}}}}}


def chart(closes, splits=(), dividends=(), low_factor=0.98):
    """A Yahoo chart payload. closes: {iso date: close}; bars stamped 14:30 UTC."""
    days = sorted(closes)
    stamps = [int((dt.datetime.fromisoformat(d + "T14:30:00") - dt.datetime(1970, 1, 1)).total_seconds()) for d in days]
    q = {"open": [closes[d] for d in days], "high": [closes[d] * 1.01 for d in days],
         "low": [closes[d] * low_factor for d in days], "close": [closes[d] for d in days],
         "volume": [1000] * len(days)}
    events = {"splits": {}, "dividends": {}}
    for d, ratio in splits:
        ts = stamps[days.index(d)] if d in days else 0
        events["splits"][str(ts)] = {"date": ts, "numerator": ratio, "denominator": 1}
    for d, amount in dividends:
        ts = stamps[days.index(d)]
        events["dividends"][str(ts)] = {"date": ts, "amount": amount}
    meta = {"currency": "USD", "regularMarketPrice": closes[days[-1]], "regularMarketTime": stamps[-1],
            "previousClose": closes[days[-2]] if len(days) > 1 else closes[days[-1]]}
    return {"chart": {"result": [{"meta": meta, "timestamp": stamps, "events": events,
                                  "indicators": {"quote": [q], "adjclose": [{"adjclose": q["close"]}]}}],
                      "error": None}}


def rss(items):
    """Yahoo headline RSS. items: [(title, RFC 822 time, link)]."""
    body = "".join("<item><title>%s</title><link>%s</link><guid>%s</guid><pubDate>%s</pubDate>"
                   "<description>%s</description></item>" % (t, l, l, when, t) for t, when, l in items)
    return "<rss><channel>%s</channel></rss>" % body


class FakeWeb:
    """Answers SEC company-facts, Yahoo chart and news URLs from dicts; counts requests."""

    def __init__(self, facts, charts, news=None, daily_index="", filings=None):
        self.facts, self.charts, self.calls = facts, charts, []
        self.filings = filings or {}      # {10-digit CIK: Atom XML}
        self.news = news or {}            # {yahoo symbol: [(title, RFC 822 time, link)]}
        self.daily_index = daily_index
        self.docs = {}                    # {url: text} filing index pages and documents

    def get_json(self, url, ttl=None):
        self.calls.append(url)
        if "companyfacts/CIK" in url:
            cik = url.split("CIK")[1].split(".")[0]
            if cik not in self.facts:
                raise net.HttpError("404 for %s" % url, 404)
            return self.facts[cik]
        raise net.HttpError("unexpected %s" % url, 404)

    def get_text(self, url, ttl=None):
        self.calls.append(url)
        if "feeds.finance.yahoo.com" in url:
            sym = url.split("s=")[1].split("&")[0]
            return rss(self.news.get(sym, []))
        if "browse-edgar" in url:
            cik = url.split("CIK=")[1].split("&")[0]
            return self.filings.get(cik, '<feed xmlns="http://www.w3.org/2005/Atom"></feed>')
        if "daily-index" in url:
            return self.daily_index
        if url in self.docs:
            return self.docs[url]
        if "/v8/finance/chart/" in url:
            sym = url.split("/v8/finance/chart/")[1].split("?")[0]
            if sym not in self.charts:
                return json.dumps({"chart": {"result": None, "error": {"description": "No data found"}}})
            return json.dumps(self.charts[sym])
        raise net.HttpError("unexpected %s" % url, 404)

    def get(self, url, ttl=None):
        return self.get_text(url, ttl).encode("utf-8")


def sec_feed(company, entries):
    """EDGAR company Atom feed. entries: [(accession, form, "items 2.02 and 9.01", ISO time, link)]."""
    body = "".join("<entry><content><accession-number>%s</accession-number><filing-type>%s</filing-type>"
                   "<items-desc>%s</items-desc><form-name>Current report</form-name></content>"
                   '<link href="%s"/><updated>%s</updated></entry>' % (acc, form, items, link, when)
                   for acc, form, items, when, link in entries)
    return ('<feed xmlns="http://www.w3.org/2005/Atom"><company-info><conformed-name>%s</conformed-name>'
            "</company-info>%s</feed>" % (company, body))


def filing_index(cik, acc, docs):
    """EDGAR's -index.htm page for one filing. docs: [(type, file name)]."""
    folder = "/Archives/edgar/data/%d/%s/" % (int(cik), acc.replace("-", ""))
    rows = "".join('<tr><td scope="row">%d</td><td scope="row">%s</td><td scope="row"><a href="%s%s">%s</a></td>'
                   '<td scope="row">%s</td><td scope="row">100</td></tr>' % (i, t, folder, f, f, t)
                   for i, (t, f) in enumerate(docs, 1))
    return '<table class="tableFile" summary="Document Format Files"><tr><th>Seq</th></tr>%s</table>' % rows


def add_filing(web, cik, acc, docs, texts):
    """Serve one filing's index page and documents ({file name: html}) from a FakeWeb."""
    base = "https://www.sec.gov/Archives/edgar/data/%d/%s/" % (int(cik), acc.replace("-", ""))
    web.docs[base + "%s-index.htm" % acc] = filing_index(cik, acc, docs)
    for name, body in texts.items():
        web.docs[base + name] = body
