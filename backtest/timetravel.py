"""A web that only knows the past: the live runner, fed what was public at a simulated moment.

The backtest and the AI replay run the unchanged runner (scripts.runner.tick) against this object instead of
net.Http. It answers the same URLs, from real data downloaded once, cut at the simulated time:

- Yahoo daily bars: only sessions that had closed (a day's bar appears at 16:00 New York time), on the share basis of
  that day (Yahoo adjusts old prices for every later split; the split factor is undone, so a split shows up on its
  day, as it did live); dividends and splits up to that day.
- SEC company facts: passed through (scripts.engine keeps only facts filed by the screen day); stored slimmed to the
  concepts the screen reads, so fourteen years of quarterly screens stay fast.
- SEC 8-K feed per company: rebuilt from the company's filing list, only filings accepted before the simulated time.
- EDGAR daily form indexes: only for days that had ended.
- Yahoo headlines: none. Old headline feeds aren't available, so a replay sees filings and prices only.

Anything else raises, so no code path can quietly read today's data.
"""

import bisect
import collections
import datetime as dt
import gzip
import json
import os
import re
import urllib.parse
from xml.sax.saxutils import escape

from scripts import net, nyse_calendar, pack, prices

FOREVER = float("inf")
HISTORY_START = dt.date(2010, 1, 1)
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK%s.json"
EMPTY_RSS = b"<rss><channel></channel></rss>"
FILING_DOC = re.compile(r"^/Archives/edgar/data/(\d+)/(\d{18})/[^/]+$")


def ny_to_utc(day, at):
    """UTC (naive) of a New York wall-clock time on `day`."""
    local = dt.datetime.combine(day, at)
    guess = local + dt.timedelta(hours=5)
    return local - dt.timedelta(hours=nyse_calendar.new_york_offset(guess))


class TimeTravelWeb:
    def __init__(self, http, store, history_end, now_utc=None, max_charts=200):
        self.http = http
        self.store = store
        self.history_end = history_end
        self.now_utc = now_utc
        self.max_charts = max_charts
        self._charts = collections.OrderedDict()
        self.fetched = 0

    # ------------------------------------------------------------ time

    def set_now(self, now_utc):
        self.now_utc = now_utc

    def ny(self):
        if self.now_utc is None:
            raise net.HttpError("replay: the simulated time is not set")
        return nyse_calendar.to_new_york(self.now_utc)

    def last_closed_day(self):
        """The latest date whose session had ended at the simulated time."""
        ny = self.ny()
        return ny.date() if ny.time() >= nyse_calendar.CLOSE else ny.date() - dt.timedelta(days=1)

    # ------------------------------------------------------------ the net.Http interface

    def get(self, url, ttl=None):
        u = urllib.parse.urlparse(url)
        if u.netloc.endswith("finance.yahoo.com") and u.path.startswith("/v8/finance/chart/"):
            return self._chart(url, u).encode("utf-8")
        if u.netloc == "feeds.finance.yahoo.com":
            return EMPTY_RSS
        if u.netloc == "www.sec.gov" and u.path == "/cgi-bin/browse-edgar":
            return self._sec_feed(urllib.parse.parse_qs(u.query)).encode("utf-8")
        if u.netloc == "www.sec.gov" and u.path.startswith("/Archives/edgar/daily-index/"):
            m = re.search(r"\.(\d{8})\.idx$", u.path)
            if not m or dt.datetime.strptime(m.group(1), "%Y%m%d").date() >= self.ny().date():
                raise net.HttpError("replay: index not published yet: %s" % url, 404)
            return self.http.get(url, FOREVER)
        if u.netloc == "data.sec.gov" and u.path.startswith("/api/xbrl/companyfacts/"):
            return json.dumps(self._facts(url)).encode("utf-8")
        m = FILING_DOC.match(u.path) if u.netloc == "www.sec.gov" else None
        if m:
            if not self._public(m.group(1), m.group(2)):
                raise net.HttpError("replay: filing not public yet: %s" % url, 404)
            return self.http.get(url, FOREVER)  # a filed document never changes
        raise net.HttpError("replay: no point-in-time source for %s" % url, 404)

    def get_text(self, url, ttl=None):
        return self.get(url, ttl).decode("utf-8", errors="replace")

    def get_json(self, url, ttl=None):
        u = urllib.parse.urlparse(url)
        if u.netloc == "data.sec.gov" and u.path.startswith("/api/xbrl/companyfacts/"):
            return self._facts(url)
        try:
            return json.loads(self.get(url, ttl))
        except ValueError:
            raise net.HttpError("not JSON from %s" % url)

    # ------------------------------------------------------------ Yahoo

    def full_chart(self, symbol):
        """The whole stored history of a symbol, parsed (kept in a small LRU)."""
        if symbol in self._charts:
            self._charts.move_to_end(symbol)
            return self._charts[symbol]
        url = prices.CHART_URL % (symbol, prices._epoch(HISTORY_START),
                                  prices._epoch(self.history_end + dt.timedelta(days=1)))
        try:
            data = json.loads(self.http.get(url, FOREVER))
            res = data["chart"]["result"][0]
        except (ValueError, KeyError, TypeError, IndexError):
            res = None
        except net.HttpError:
            res = None
        chart = None
        if res and res.get("timestamp"):
            events = res.get("events") or {}
            splits = []
            for e in (events.get("splits") or {}).values():
                num, den = e.get("numerator"), e.get("denominator")
                if num and den:
                    splits.append((prices._ny_date(e["date"]), float(num) / float(den), e))
            chart = {"res": res, "stamps": res["timestamp"],
                     "dates": [prices._ny_date(ts) for ts in res["timestamp"]],
                     "splits": sorted(splits, key=lambda s: s[0]),
                     "dividends": sorted(((prices._ny_date(e["date"]), e)
                                          for e in (events.get("dividends") or {}).values()), key=lambda d: d[0])}
        self._charts[symbol] = chart
        if len(self._charts) > self.max_charts:
            self._charts.popitem(last=False)
        return chart

    def _chart(self, url, u):
        symbol = urllib.parse.unquote(u.path.rsplit("/", 1)[-1])
        q = urllib.parse.parse_qs(u.query)
        p1, p2 = int(q["period1"][0]), int(q["period2"][0])
        chart = self.full_chart(symbol)
        if chart is None:
            return json.dumps({"chart": {"result": None, "error": {"description": "no data for %s" % symbol}}})
        visible = self.last_closed_day().isoformat()
        stamps, dates = chart["stamps"], chart["dates"]
        lo = bisect.bisect_left(stamps, p1)
        hi = min(bisect.bisect_left(stamps, p2), bisect.bisect_right(dates, visible))
        factor = 1.0
        for when, ratio, _ in chart["splits"]:
            if when > visible:
                factor *= ratio  # undo Yahoo's adjustment for splits that hadn't happened yet
        res = chart["res"]
        quote = (res.get("indicators", {}).get("quote") or [{}])[0]
        adj = ((res.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []

        def cut(values, scale):
            out = []
            for v in values[lo:hi]:
                out.append(v * scale if v is not None and scale != 1.0 else v)
            return out

        new_quote = {k: cut(quote.get(k) or [], factor) for k in ("open", "high", "low", "close")}
        new_quote["volume"] = cut(quote.get("volume") or [], 1.0 / factor)
        first = dates[lo] if lo < hi else "9999"
        events = {"splits": {}, "dividends": {}}
        for when, _, e in chart["splits"]:
            if first <= when <= visible:
                events["splits"][str(e["date"])] = e
        for when, e in chart["dividends"]:
            if first <= when <= visible:
                events["dividends"][str(e["date"])] = dict(e, amount=float(e.get("amount") or 0) * factor)
        out = {"meta": {"currency": (res.get("meta") or {}).get("currency"), "symbol": symbol},
               "timestamp": stamps[lo:hi], "events": events,
               "indicators": {"quote": [new_quote], "adjclose": [{"adjclose": cut(adj, factor)}]}}
        return json.dumps({"chart": {"result": [out], "error": None}})

    # ------------------------------------------------------------ SEC

    def _facts(self, url):
        cik = re.search(r"CIK(\d{10})", url).group(1)
        path = os.path.join(self.store, "facts", "%s.json.gz" % cik)
        if os.path.isfile(path):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        else:
            try:
                raw = self.http.get_json(url, FOREVER)
            except net.HttpError as e:
                if e.status != 404:
                    raise
                raw = {"missing": True}
            wanted = {c for names in pack.facts().CONCEPTS.values() for c in names}
            gaap = (raw.get("facts") or {}).get("us-gaap") or {}
            data = {"cik": raw.get("cik"), "entityName": raw.get("entityName"), "missing": raw.get("missing"),
                    "facts": {"us-gaap": {c: gaap[c] for c in wanted if c in gaap}}}
            del raw
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with gzip.open(path + ".%d.tmp" % os.getpid(), "wt", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(path + ".%d.tmp" % os.getpid(), path)
            try:
                os.unlink(self.http.cache_path(url))  # the slim copy replaces the full download
            except OSError:
                pass
            self.fetched += 1
        if data.get("missing"):
            raise net.HttpError("no SEC facts for CIK %s" % cik, 404)
        return data

    def submissions(self, cik):
        return self.http.get_json(SUBMISSIONS_URL % str(cik).zfill(10), FOREVER)

    def _public(self, cik, acc_digits):
        """Whether a filing (accession without dashes) was accepted before the simulated time."""
        try:
            recent = (self.submissions(cik).get("filings") or {}).get("recent") or {}
        except net.HttpError:
            return False
        now = self.ny().strftime("%Y-%m-%dT%H:%M:%S")
        for i, acc in enumerate(recent.get("accessionNumber") or []):
            if acc.replace("-", "") == acc_digits:
                accepted = (recent["acceptanceDateTime"][i] or "")[:19]
                return bool(accepted) and accepted < now
        return False

    def _sec_feed(self, q):
        """The company's 8-Ks accepted before the simulated time, newest first, as EDGAR's Atom feed."""
        cik = (q.get("CIK") or ["0"])[0].zfill(10)
        form = (q.get("type") or ["8-K"])[0]
        count = int((q.get("count") or ["10"])[0])
        try:
            sub = self.submissions(cik)
        except net.HttpError:
            sub = {}
        recent = ((sub.get("filings") or {}).get("recent")) or {}
        now = self.ny().strftime("%Y-%m-%dT%H:%M:%S")  # EDGAR's acceptance times are New York time
        entries = []
        for i, f in enumerate(recent.get("form") or []):
            if f != form and not f.startswith(form + "/"):
                continue
            accepted = (recent["acceptanceDateTime"][i] or "")[:19]
            if not accepted or accepted >= now:
                continue
            acc = recent["accessionNumber"][i]
            link = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (
                int(cik), acc.replace("-", ""), recent.get("primaryDocument", [""] * (i + 1))[i])
            items = (recent.get("items") or [""] * (i + 1))[i] or ""
            local = dt.datetime.strptime(accepted, "%Y-%m-%dT%H:%M:%S")
            utc = local - dt.timedelta(hours=nyse_calendar.new_york_offset(local + dt.timedelta(hours=5)))
            entries.append((accepted, "<entry><updated>%sZ</updated><link href=\"%s\"/><content>"
                                      "<filing-type>%s</filing-type><accession-number>%s</accession-number>"
                                      "<items-desc>items %s</items-desc><form-name>%s</form-name></content>"
                                      "</entry>" % (utc.isoformat(), escape(link), escape(f), escape(acc),
                                                    escape(items.replace(",", " ")), "Current report")))
        entries.sort(reverse=True)
        name = escape(sub.get("name") or "")
        return ("<feed><company-info><conformed-name>%s</conformed-name></company-info>%s</feed>"
                % (name, "".join(e for _, e in entries[:count])))
