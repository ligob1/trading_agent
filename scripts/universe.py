"""The S&P 500 universe: State Street's daily SPY holdings, plus CIK, ISIN and sector for every company.

    python3 -m scripts.universe            # writes trader/universe.csv and trader/universe.meta.json

Rows that aren't stocks (cash, futures, rights, disclaimers) are dropped. Tickers keep the exchange spelling
(BRK.B); `yahoo` holds Yahoo's spelling (BRK-B). Companies with two share classes (GOOGL/GOOG) keep both rows with the
same CIK; the portfolio rules hold only one class per company.
"""

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

from . import isin, net, pack, paths, secretstore, sectors

SSGA_URL = ("https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/"
            "holdings-daily-us-en-spy.xlsx")
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK%s.json"
TICKER_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
NOT_STOCKS = re.compile(r"\b(CASH|FUTURES?|E-?MINI|US DOLLAR|CVR|RIGHTS?|WARRANTS?)\b")
FIELDS = ("ticker", "yahoo", "name", "cusip", "isin", "cik", "sic", "sector", "spy_weight")
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


class UniverseError(Exception):
    pass


def read_xlsx(data):
    """Rows (lists of cell strings) of the first sheet of an .xlsx file, standard library only."""
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
    sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
    rows = []
    for r in ET.fromstring(z.read(sheet)).findall(".//m:sheetData/m:row", NS):
        cells = []
        for c in r.findall("m:c", NS):
            v, t = c.find("m:v", NS), c.get("t")
            if t == "inlineStr":
                cells.append("".join(x.text or "" for x in c.iter("{%s}t" % NS["m"])))
            elif v is None:
                cells.append("")
            else:
                cells.append(shared[int(v.text)] if t == "s" else v.text)
        rows.append(cells)
    return rows


def holdings(rows):
    """(as_of text, [{ticker, name, cusip, spy_weight}]) from the SSGA sheet rows."""
    as_of = None
    header = None
    for i, r in enumerate(rows):
        if len(r) >= 2 and r[0].strip().rstrip(":") == "Holdings" and "as of" in r[1].lower():
            as_of = r[1].split("As of", 1)[-1].split("as of", 1)[-1].strip()
        if r[:2] == ["Name", "Ticker"]:
            header = i
            break
    if header is None:
        raise UniverseError("no Name/Ticker header in the holdings file")
    cols = rows[header]
    out = []
    for r in rows[header + 1:]:
        rec = dict(zip(cols, r + [""] * (len(cols) - len(r))))
        t, name, cusip = rec.get("Ticker", "").strip().upper(), rec.get("Name", "").strip(), rec.get("Identifier", "")
        try:
            weight = float(rec.get("Weight", ""))
        except ValueError:
            continue
        if not TICKER_RE.match(t) or not isin.cusip_is_valid(cusip) or weight <= 0:
            continue
        if NOT_STOCKS.search(name.upper()):
            continue
        out.append({"ticker": t, "name": " ".join(name.split()), "cusip": cusip.strip().upper(),
                    "spy_weight": round(weight, 6)})
    return as_of, out


def parse_as_of(text):
    """"25-Nov-2026" -> "2026-11-25" (None if unreadable)."""
    try:
        return dt.datetime.strptime((text or "").strip(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


def enrich(rows, ciks, submissions):
    """Add yahoo, isin, cik, sic and sector. ciks: {ticker: cik10}; submissions(cik10) -> SEC submissions dict."""
    out, missing = [], []
    for r in rows:
        cik = ciks.get(r["ticker"])
        if not cik:
            missing.append(r["ticker"])
            continue
        sub = submissions(cik) or {}
        sic = str(sub.get("sic") or "").strip()
        out.append(dict(r, yahoo=r["ticker"].replace(".", "-"), isin=isin.isin_from_cusip(r["cusip"]),
                        cik=cik, sic=sic, sector=sectors.sector_for(sic)))
    return out, missing


def write(rows, meta, folder=None):
    folder = paths.ensure_dir(folder or paths.TRADER)
    path = os.path.join(folder, "universe.csv")
    with open(path + ".tmp", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in sorted(rows, key=lambda r: -r["spy_weight"]):
            w.writerow({k: r.get(k, "") for k in FIELDS})
    os.replace(path + ".tmp", path)
    with open(os.path.join(folder, "universe.meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
        fh.write("\n")
    return path


def load(folder=None):
    """[row dicts] from trader/universe.csv (spy_weight as float)."""
    path = os.path.join(folder or paths.TRADER, "universe.csv")
    if not os.path.isfile(path):
        raise UniverseError("no %s: run `python3 -m scripts.universe`" % path)
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["spy_weight"] = float(r["spy_weight"] or 0)
    return rows


def build(web, folder=None, today=None):
    """Download, enrich and write the universe. Returns (path, meta)."""
    as_of_text, rows = holdings(read_xlsx(web.get(SSGA_URL, ttl=6 * 3600)))
    if len(rows) < 400:
        raise UniverseError("only %d stocks in the SPY holdings file; expected about 500" % len(rows))

    class Fetcher(object):  # the shape facts.ticker_ciks() expects
        def json(self, url, name):
            return web.get_json(url, ttl=7 * 86400)

    ciks = {t: c for t, (c, _) in pack.facts().ticker_ciks(Fetcher()).items()}
    enriched, missing = enrich(rows, ciks, lambda cik: web.get_json(SUBMISSIONS_URL % cik, ttl=30 * 86400))
    meta = {"source": SSGA_URL, "holdings_as_of": parse_as_of(as_of_text) or as_of_text,
            "built": (today or dt.date.today()).isoformat(), "stocks": len(enriched),
            "no_cik": missing}
    return write(enriched, meta, folder), meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build trader/universe.csv from State Street's SPY holdings.")
    ap.add_argument("--secrets", help="secrets file (for the SEC User-Agent)")
    a = ap.parse_args(argv)
    try:
        ua = secretstore.load(a.secrets, required=(secretstore.SEC_UA,))[secretstore.SEC_UA]
        path, meta = build(net.Http(sec_user_agent=ua))
    except (UniverseError, net.HttpError, secretstore.SecretsError) as e:
        print("universe: %s" % e, file=sys.stderr)
        return 1
    print("Wrote %s: %d stocks, holdings as of %s." % (path, meta["stocks"], meta["holdings_as_of"]))
    if meta["no_cik"]:
        print("No SEC CIK for: %s (left out)." % ", ".join(meta["no_cik"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
