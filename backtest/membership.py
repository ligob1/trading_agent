"""Who was in the S&P 500 on a past date, with the SEC CIK and today's Yahoo symbol of each company.

Sources (downloaded once, kept in backtest/cache/):
- members by date: github.com/fja05680/sp500 ("S&P 500 Historical Components & Changes (Updated).csv", from Andreas
  Clenow's list to 2019, then Wikipedia's changes);
- ticker -> CIK on a date: old revisions of Wikipedia's "List of S&P 500 companies" (the CIK column exists from
  2014), then SEC's current ticker list;
- sector: the SIC code in each company's SEC filing list (same mapping as the live universe).

A company that changed its ticker (FB -> META) is traded under today's ticker, so Yahoo's history finds it. A company
that no longer exists keeps its old ticker; Yahoo usually has no prices for it, so it can't be bought. That leaves a
survivorship gap, which each run reports (see backtest/run.py).
"""

import csv
import datetime as dt
import io
import re

from scripts import net, sectors

MEMBERS_URL = ("https://raw.githubusercontent.com/fja05680/sp500/master/"
               "S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv")
WIKI_API = ("https://en.wikipedia.org/w/api.php?action=query&prop=revisions&titles=List_of_S%26P_500_companies"
            "&rvlimit=1&rvstart={}T00:00:00Z&rvdir=older&rvprop=ids%7Ctimestamp&format=json")
WIKI_RAW = "https://en.wikipedia.org/w/index.php?oldid=%d&action=raw"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
FOREVER = float("inf")
_SYMBOL = re.compile(r"\{\{\s*(?:nyse|nasdaq|NYSE|NASDAQ|Nyse|Nasdaq)\w*\s*\|\s*([A-Za-z.]{1,6})\s*\}\}")
_CIK = re.compile(r"\b(\d{10})\b")


def parse_members(text):
    """[(iso date, [tickers])] oldest first."""
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        out.append((r["date"], [t.strip().upper() for t in r["tickers"].split(",") if t.strip()]))
    return sorted(out)


def parse_wiki(text):
    """{ticker: cik10} from one revision's wikitext (rows without a CIK are ignored)."""
    out = {}
    for row in re.split(r"\n\|-", text):
        s, c = _SYMBOL.search(row), _CIK.search(row)
        if s and c:
            out.setdefault(s.group(1).upper(), c.group(1))
    return out


def half_years(start_year, end_year):
    return ["%d-%s" % (y, md) for y in range(start_year, end_year + 1) for md in ("01-01", "07-01")]


class Membership:
    def __init__(self, http, today, wiki_from=2014):
        self.http = http
        self.history = parse_members(http.get_text(MEMBERS_URL, FOREVER))
        self.snapshots = []  # [(iso date, {ticker: cik})]
        for stamp in half_years(wiki_from, today.year):
            if stamp > today.isoformat():
                break
            # the revision id for a past date never changes, so the lookup is cached for good
            meta = http.get_json(WIKI_API.format(stamp), FOREVER)
            page = list(meta["query"]["pages"].values())[0]
            rev = page["revisions"][0]["revid"]
            self.snapshots.append((stamp, parse_wiki(http.get_text(WIKI_RAW % rev, FOREVER))))
        sec = http.get_json(SEC_TICKERS, 7 * 86400)
        self.current = {}   # ticker -> cik10, today
        self.by_cik = {}    # cik10 -> today's first-listed ticker
        for v in sec.values():
            t, cik = v["ticker"].upper().replace("-", "."), str(v["cik_str"]).zfill(10)
            self.current.setdefault(t, cik)
            self.by_cik.setdefault(cik, t)
        self._sub = {}

    def members_on(self, day):
        iso = day.isoformat()
        best = None
        for d, tickers in self.history:
            if d > iso:
                break
            best = tickers
        return list(best or [])

    def cik_for(self, ticker, day):
        """The CIK of `ticker` on `day`: the Wikipedia snapshot closest in time that lists it, else SEC today."""
        found = [(abs((dt.date.fromisoformat(d) - day).days), cik) for d, snap in self.snapshots
                 for t, cik in snap.items() if t == ticker]
        if found:
            return min(found)[1]
        return self.current.get(ticker)

    def submissions(self, cik):
        if cik not in self._sub:
            try:
                sub = self.http.get_json("https://data.sec.gov/submissions/CIK%s.json" % cik, FOREVER)
            except net.HttpError:
                sub = {}
            self._sub[cik] = {"name": sub.get("name") or "", "sic": str(sub.get("sic") or "").strip()}
        return self._sub[cik]

    def universe(self, day):
        """(rows in scripts.universe's format, meta with what couldn't be mapped)."""
        rows, no_cik, delisted, seen = [], [], [], set()
        for t in self.members_on(day):
            cik = self.cik_for(t, day)
            if not cik:
                no_cik.append(t)
                continue
            now_ticker = self.by_cik.get(cik)
            if now_ticker:
                # renamed companies trade under today's ticker; a second share class keeps its own
                ticker = t if self.current.get(t) == cik else now_ticker
                yahoo = ticker.replace(".", "-")
            else:
                ticker = t
                owner = self.current.get(t)
                yahoo = "" if owner and owner != cik else t.replace(".", "-")  # the ticker went to someone else
                delisted.append(t)
            if (ticker, cik) in seen:
                continue
            seen.add((ticker, cik))
            sub = self.submissions(cik)
            rows.append({"ticker": ticker, "yahoo": yahoo, "name": sub["name"].upper(), "cusip": "", "isin": "",
                         "cik": cik, "sic": sub["sic"], "sector": sectors.sector_for(sub["sic"]),
                         "spy_weight": 1.0, "listed_as": t})
        rows = [r for r in rows if r["yahoo"]]
        meta = {"day": day.isoformat(), "members": len(self.members_on(day)), "rows": len(rows),
                "no_cik": sorted(no_cik), "no_longer_listed": sorted(delisted)}
        return rows, meta

