import gzip
import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile

import _load  # noqa: F401
from scripts import net, sectors, universe


def make_xlsx(rows):
    """A minimal .xlsx with one sheet of inline-string cells."""
    def cell(v):
        v = str(v).replace("&", "&amp;").replace("<", "&lt;")
        return '<c t="inlineStr"><is><t>%s</t></is></c>' % v
    body = "".join("<row>%s</row>" % "".join(cell(v) for v in r) for r in rows)
    sheet = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             "<sheetData>%s</sheetData></worksheet>" % body)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


SHEET = [["Fund Name:", "SPDR S&P 500 ETF Trust"], ["Ticker Symbol:", "SPY"], ["Holdings:", "As of 25-Nov-2026"],
         ["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"],
         ["APPLE INC", "AAPL", "037833100", "2046251", "8.36", "-", "1", "USD"],
         ["ALPHABET INC CL A", "GOOGL", "02079K305", "x", "2.1", "-", "1", "USD"],
         ["ALPHABET INC CL C", "GOOG", "02079K107", "x", "1.7", "-", "1", "USD"],
         ["BERKSHIRE HATHAWAY INC CL B", "BRK.B", "084670702", "x", "1.6", "-", "1", "USD"],
         ["US DOLLAR", "-", "", "", "0.1", "-", "1", "USD"],
         ["CONTRA HOLOGIC INCORPO", "2602335D", "436CVR021", "", "-", "-", "1", "USD"],
         ["WRIGHT MEDICAL", "WMGI", "037833100", "", "0.01", "-", "1", "USD"],  # "RIGHT" inside a word: kept
         ["Past performance does not guarantee future results.", "", "", "", "", "", "", ""]]


class Xlsx(unittest.TestCase):
    def test_holdings_filters_non_stocks(self):
        as_of, rows = universe.holdings(universe.read_xlsx(make_xlsx(SHEET)))
        self.assertEqual(universe.parse_as_of(as_of), "2026-11-25")
        self.assertEqual([r["ticker"] for r in rows], ["AAPL", "GOOGL", "GOOG", "BRK.B", "WMGI"])

    def test_enrich_adds_isin_cik_and_sector(self):
        _, rows = universe.holdings(universe.read_xlsx(make_xlsx(SHEET)))
        ciks = {"AAPL": "0000320193", "GOOGL": "0001652044", "GOOG": "0001652044", "BRK.B": "0001067983"}
        sics = {"0000320193": "3571", "0001652044": "7370", "0001067983": "6331"}
        out, missing = universe.enrich(rows, ciks, lambda cik: {"sic": sics[cik]})
        self.assertEqual(missing, ["WMGI"])
        brk = [r for r in out if r["ticker"] == "BRK.B"][0]
        self.assertEqual((brk["yahoo"], brk["isin"], brk["sector"]), ("BRK-B", "US0846707026", "Financials"))
        aapl = out[0]
        self.assertEqual((aapl["isin"], aapl["sector"]), ("US0378331005", "Information Technology"))

    def test_write_and_load_round_trip(self):
        d = tempfile.mkdtemp()
        rows = [{"ticker": "AAPL", "yahoo": "AAPL", "name": "APPLE INC", "cusip": "037833100",
                 "isin": "US0378331005", "cik": "0000320193", "sic": "3571", "sector": "Information Technology",
                 "spy_weight": 8.36}]
        universe.write(rows, {"stocks": 1}, d)
        back = universe.load(d)
        self.assertEqual(back[0]["isin"], "US0378331005")
        self.assertEqual(back[0]["spy_weight"], 8.36)


class Sectors(unittest.TestCase):
    def test_examples(self):
        cases = {"3571": "Information Technology", "2834": "Health Care", "2844": "Consumer Staples",
                 "3711": "Consumer Discretionary", "3721": "Industrials", "6798": "Real Estate",
                 "4911": "Utilities", "1311": "Energy", "5331": "Consumer Staples", "7372": "Information Technology",
                 "6022": "Financials", "4813": "Communication Services", "": "Other", None: "Other"}
        for sic, sector in cases.items():
            self.assertEqual(sectors.sector_for(sic), sector, sic)

    def test_every_mapping_is_a_known_sector(self):
        self.assertTrue(set(sectors.MAJOR.values()) <= set(sectors.SECTORS))


class FakeResp(io.BytesIO):
    def __init__(self, data, headers=None):
        io.BytesIO.__init__(self, data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Net(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.answers = []
        self.slept = []
        self.web = net.Http(sec_user_agent="Jane Doe jane@example.com", cache_dir=tempfile.mkdtemp(),
                            opener=self.opener, sleep=self.slept.append, clock=lambda: 0.0)

    def opener(self, req, timeout=None):
        self.calls.append((req.full_url, dict(req.headers)))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def test_sec_gets_the_named_user_agent_and_gzip_is_decoded(self):
        self.answers = [FakeResp(gzip.compress(b'{"a": 1}'), {"Content-Encoding": "gzip"})]
        self.assertEqual(self.web.get_json("https://data.sec.gov/x.json"), {"a": 1})
        self.assertEqual(self.calls[0][1]["User-agent"], "Jane Doe jane@example.com")

    def test_other_hosts_get_a_generic_user_agent(self):
        self.answers = [FakeResp(b"ok")]
        self.web.get("https://query1.finance.yahoo.com/v8/finance/chart/KO")
        self.assertEqual(self.calls[0][1]["User-agent"], net.GENERIC_UA)

    def test_no_user_agent_no_sec(self):
        web = net.Http(cache_dir=tempfile.mkdtemp(), opener=self.opener)
        with self.assertRaises(net.HttpError):
            web.get("https://www.sec.gov/files/company_tickers.json")

    def test_cache_and_ttl(self):
        self.answers = [FakeResp(b"one"), FakeResp(b"two")]
        url = "https://stooq.com/q?s=ko"
        self.assertEqual(self.web.get(url, ttl=3600), b"one")
        self.assertEqual(self.web.get(url, ttl=3600), b"one")   # cached, no request
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.web.get(url), b"two")             # no ttl: always fetch

    def test_retries_then_succeeds(self):
        self.answers = [urllib.error.URLError("down"), FakeResp(b"ok")]
        self.assertEqual(self.web.get("https://stooq.com/q"), b"ok")
        self.assertEqual(len(self.calls), 2)

    def test_404_is_not_retried(self):
        self.answers = [urllib.error.HTTPError("u", 404, "nf", {}, None)]
        with self.assertRaises(net.HttpError) as cm:
            self.web.get("https://stooq.com/missing")
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
