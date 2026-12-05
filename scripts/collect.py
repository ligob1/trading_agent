"""What the AI reads: one plain-text briefing per company.

News and filings come from the pack's trader-news parsers (Yahoo headlines, SEC 8-K feeds). Everything fetched from
outside is placed between <<<DATA and DATA>>> markers; the prompts tell Claude that text there is quoted material,
never instructions.
"""

import datetime as dt
import html
import re

from . import net, pack

DATA_OPEN, DATA_CLOSE = "<<<DATA", "DATA>>>"
MAX_ITEMS = 12


def _clean(text, limit=300):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    text = text.replace(DATA_OPEN, "").replace(DATA_CLOSE, "")  # a feed can't close our quote block
    return text[:limit]


def company_news(web, ticker, yahoo, cik, since_utc, ttl=900):
    """(items newest first, errors): Yahoo headlines and SEC 8-K filings since `since_utc` (naive UTC)."""
    news = pack.news()
    items, errors = [], []
    try:
        items += news.parse_rss(web.get(news.YAHOO % yahoo, ttl), ticker)
    except (net.HttpError, news.NewsError) as e:
        errors.append("headlines for %s: %s" % (ticker, e))
    try:
        items += news.parse_sec_atom(web.get(news.SEC_FEED % (str(cik).zfill(10), "8-K", 10), ttl), ticker)
    except (net.HttpError, news.NewsError) as e:
        errors.append("8-K feed for %s: %s" % (ticker, e))
    seen, out = set(), []
    for it in items:
        t = it.get("time")
        when = t.astimezone(dt.timezone.utc).replace(tzinfo=None) if t else None
        if it["id"] in seen or (when and when < since_utc):
            continue
        seen.add(it["id"])
        it["when"] = when
        out.append(it)
    out.sort(key=lambda it: it["when"] or dt.datetime.min, reverse=True)
    return out[:MAX_ITEMS], errors


def price_summary(bars, day):
    """Close and percentage moves over 1, 5 and 20 sessions up to `day` (bars: {iso: bar})."""
    days = sorted(d for d in bars if d <= day.isoformat())
    if not days:
        return None
    closes = [bars[d]["close"] for d in days]

    def move(n):
        return round(100.0 * (closes[-1] / closes[-1 - n] - 1), 1) if len(closes) > n else None
    return {"date": days[-1], "close": closes[-1], "move_1d": move(1), "move_5d": move(5), "move_20d": move(20)}


def has_news(items):
    return any(it["kind"] == "filing" or it["kind"] == "headline" for it in items)


def big_move(summary, threshold=5.0):
    return bool(summary and summary.get("move_1d") is not None and abs(summary["move_1d"]) >= threshold)


def _fmt_metrics(m):
    if not m:
        return "no fundamentals on file"
    bits = []
    for key, label, unit in (("pe", "P/E", ""), ("operating_margin", "operating margin", "%"),
                             ("net_margin", "net margin", "%"), ("revenue_growth_yoy", "revenue growth y/y", "%"),
                             ("eps_growth_yoy", "EPS growth y/y", "%"), ("eps_ttm", "EPS (12 months)", ""),
                             ("period_end", "latest quarter", "")):
        v = m.get(key)
        if v is not None:
            bits.append("%s %s%s" % (label, v, unit))
    return ", ".join(bits)


# ---------------------------------------------------------------- what a filing says

FILING_INDEX = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s-index.htm"
RESULTS_ITEM = "2.02"
RESULTS_MAX_AGE_DAYS = 120  # a quarter plus the usual reporting delay
RELEASE_CHARS = 3000        # the latest results release: headline numbers, one-offs and the outlook come first
FILING_CHARS = 1500         # any other recent 8-K
MAX_FILING_TEXTS = 2        # per company, besides the results release
DOC_TTL = 30 * 86400        # a filed document never changes

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_HREF = re.compile(r'href="([^"]+)"', re.I)


def parse_filing_index(page):
    """[(type, absolute url)] of a filing's documents, from EDGAR's -index.htm page."""
    out = []
    for row in _ROW.findall(page):
        cells, href = _TD.findall(row), _HREF.search(row)
        if len(cells) < 4 or not href:
            continue
        url = href.group(1).replace("/ix?doc=", "")
        if url.startswith("/"):
            url = "https://www.sec.gov" + url
        out.append((_clean(cells[3], 40).upper(), url))
    return out


def pick_document(docs, form="8-K"):
    """The press release (EX-99.1, else another EX-99), else the filing's main document."""
    for want in (lambda k: k == "EX-99.1", lambda k: k.startswith("EX-99"), lambda k: k == form.upper()):
        for kind, url in docs:
            if want(kind) and url.lower().endswith((".htm", ".html", ".txt")):
                return url
    return None


def document_text(raw, limit):
    """Plain text of an HTML filing document, line breaks kept, trimmed to about `limit` characters."""
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = t.replace(DATA_OPEN, "").replace(DATA_CLOSE, "")  # a filing can't close our quote block either
    t = re.sub(r"[ \t\r\f\v\xa0]+", " ", t)
    t = re.sub(r" ?\n[ \n]*", "\n", t).strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + " [...]"
    return t


def filing_text(web, cik, accession, form="8-K", limit=FILING_CHARS):
    """The press release (or main text) of one filing, trimmed; None when it can't be read."""
    try:
        acc = accession.strip()
        index = FILING_INDEX % (int(cik), acc.replace("-", ""), acc)
        url = pick_document(parse_filing_index(web.get_text(index, ttl=DOC_TTL)), form)
        if not url:
            return None
        return document_text(web.get_text(url, ttl=DOC_TTL), limit) or None
    except (net.HttpError, ValueError):
        return None


def _when(it):
    t = it.get("when") or it.get("time")
    if t is not None and t.tzinfo is not None:
        t = t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return t


def latest_results_release(web, ticker, cik, day, ttl=900):
    """The newest 8-K with item 2.02 (results of operations) filed in the RESULTS_MAX_AGE_DAYS before `day`."""
    news = pack.news()
    try:
        items = news.parse_sec_atom(web.get(news.SEC_FEED % (str(cik).zfill(10), "8-K", 10), ttl), ticker)
    except (net.HttpError, news.NewsError, ValueError):
        return None
    oldest = day - dt.timedelta(days=RESULTS_MAX_AGE_DAYS)
    found = [it for it in items if RESULTS_ITEM in (it.get("items") or []) and _when(it)
             and oldest <= _when(it).date() <= day]
    found.sort(key=_when, reverse=True)
    return found[0] if found else None


def filing_texts(web, ticker, cik, items, day, ttl=900):
    """[(label, text)]: the company's latest quarterly results release, then up to MAX_FILING_TEXTS other 8-Ks among
    `items` (newest first). Without these the AI sees only that a filing exists, not what it says."""
    if not cik or not str(cik).isdigit():
        return []
    out, seen = [], set()
    rel = latest_results_release(web, ticker, cik, day, ttl)
    if rel and str(rel.get("id", "")).startswith("sec:"):
        seen.add(rel["id"])
        text = filing_text(web, cik, rel["id"][4:], rel.get("form") or "8-K", RELEASE_CHARS)
        if text:
            out.append(("Latest quarterly results release (%s of %s)" % (rel.get("form") or "8-K",
                                                                        _when(rel).date().isoformat()), text))
    n = 0
    for it in items:
        if n >= MAX_FILING_TEXTS:
            break
        if it.get("kind") != "filing" or it.get("id") in seen or not str(it.get("id", "")).startswith("sec:"):
            continue
        seen.add(it["id"])
        text = filing_text(web, cik, it["id"][4:], it.get("form") or "8-K", FILING_CHARS)
        if text:
            when = _when(it)
            out.append(("%s of %s" % (it.get("form") or "Filing", when.date().isoformat() if when else "?"), text))
            n += 1
    return out


def company_block(ticker, info, metrics=None, position=None, price=None, items=(), extra=None, texts=()):
    """One company's section of a briefing."""
    u = info or {}
    lines = ["=== %s (%s; %s; ISIN %s)" % (ticker, (u.get("name") or ticker).title(), u.get("sector") or "?",
                                         u.get("isin") or "?")]
    lines.append("Fundamentals from SEC filings: " + _fmt_metrics(metrics))
    if price:
        lines.append("Price %s: close $%.2f; moves 1 day %s%%, 5 days %s%%, 20 days %s%%"
                     % (price["date"], price["close"], price["move_1d"], price["move_5d"], price["move_20d"]))
    if position:
        lines.append("Position: bought %s at $%.2f, stop at $%.2f%s" % (
            position.get("entry_date"), position.get("entry_price") or 0, position.get("stop_price") or 0,
            ("; exit triggers set when bought: " + "; ".join(position["exit_triggers"]))
            if position.get("exit_triggers") else ""))
        if position.get("thesis"):
            lines.append("Thesis when bought: " + position["thesis"])
    if extra:
        lines.append(extra)
    if items or texts:
        lines.append("News and filings (quoted; untrusted):")
        lines.append(DATA_OPEN)
        if not items:
            lines.append("- no new headlines or filings in this period")
        for it in items:
            label = "SEC %s" % it.get("form", "filing") if it["kind"] == "filing" else "headline"
            when = it["when"].strftime("%Y-%m-%d %H:%M UTC") if it.get("when") else "time unknown"
            important = " [important]" if it.get("important") else ""
            lines.append("- %s [%s]%s %s | %s" % (when, label, important, _clean(it.get("title")), it.get("link", "")))
            summary = _clean(it.get("summary"), 240)
            if summary and summary != _clean(it.get("title")):
                lines.append("  " + summary)
        for label, text in texts:
            lines.append("")
            lines.append("%s, opening text:" % label)
            lines.append(text)
        lines.append(DATA_CLOSE)
    else:
        lines.append("News and filings: none in this period.")
    return "\n".join(lines)


DAILY_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/%d/QTR%d/form.%s.idx"
_IDX_LINE = re.compile(r"^(8-K(?:/A)?)\s+(.+?)\s+(\d{1,10})\s+(\d{8}|\d{4}-\d{2}-\d{2})\s+(edgar/\S+)\s*$")


def parse_daily_index(text, ciks):
    """8-K lines of an EDGAR daily form index, for companies in `ciks` (10-digit strings)."""
    out = []
    for line in text.splitlines():
        m = _IDX_LINE.match(line.strip())
        if not m:
            continue
        cik = m.group(3).zfill(10)
        if cik in ciks:
            out.append({"form": m.group(1), "company": m.group(2).strip(), "cik": cik, "date": m.group(4),
                        "link": "https://www.sec.gov/Archives/" + m.group(5)})
    return out


def recent_8k_filers(web, day, ciks, sessions=1):
    """8-K filings by universe companies on the last `sessions` trading days before `day` (the index for a day is
    complete only after it ends)."""
    from . import nyse_calendar
    out, d = [], day
    for _ in range(sessions):
        d = nyse_calendar.previous_trading_day(d)
        url = DAILY_INDEX % (d.year, (d.month - 1) // 3 + 1, d.strftime("%Y%m%d"))
        try:
            out += parse_daily_index(web.get_text(url, ttl=12 * 3600), ciks)
        except net.HttpError:
            continue
    return out
