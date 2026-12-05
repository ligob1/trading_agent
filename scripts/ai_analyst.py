"""The AI layer: Claude Code headless on your subscription, with no tools; its JSON is checked by code; rules decide.

Jobs
- vet (RULES+AI): before buys, look for red flags the screen's numbers can't show; vetoed stocks are followed as
  "shadow" positions in the track record, to see whether vetoes help.
- watch (RULES+AI, AI PICKS): held positions with new filings or headlines or a +-5% day, twice a day and on news
  alarms; sells only on a broken thesis with confidence >= 0.6.
- pick (AI PICKS, each morning): triage (which companies deserve a look) then decide (buy / sell / hold with a thesis
  and exit triggers), inside fixed limits.

Every call is logged in journal/ai/<day>/. A failed call is retried once and then skipped; the caller says so in the
message, and rule-based signals still go out.
"""

import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess

try:
    import resource
except ImportError:  # pragma: no cover (not on Windows)
    resource = None

from . import collect, nyse_calendar, pack, paths, targets

MIN_SELL_CONFIDENCE = 0.6
QUICK_SELL_CONFIDENCE = 0.8


class AIError(Exception):
    pass


# ---------------------------------------------------------------- prompts and schemas

def prompt_version():
    with open(os.path.join(paths.PROMPTS, "VERSION"), encoding="utf-8") as fh:
        return fh.read().strip()


LESSON_AREA = {"vet": "vet", "watch": "watch", "triage": "pick", "decide": "pick"}


def approved_lessons(job):
    """(header, [lesson lines]) from prompts/lessons.md that apply to `job`. A lesson line reads
    "- [area] text (L-0001)", area one of vet, watch, pick, all; lessons are added only by the owner's decision."""
    path = os.path.join(paths.PROMPTS, "lessons.md")
    if not os.path.isfile(path):
        return "", []
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().strip().splitlines()
    header = lines[0] if lines else ""
    area = LESSON_AREA.get(job)
    out = []
    for line in lines[1:]:
        m = re.match(r"^- \[(vet|watch|pick|all)\] (.+)$", line.strip())
        if m and area and m.group(1) in (area, "all"):
            out.append("- " + m.group(2))
    return header, out


def load_prompt(job):
    name = {"triage": "pick_triage", "decide": "pick_decide"}.get(job, job)
    parts = []
    for f in ("common.md", name + ".md"):
        with open(os.path.join(paths.PROMPTS, f), encoding="utf-8") as fh:
            parts.append(fh.read().strip())
    header, lessons = approved_lessons(job)
    if lessons:
        parts.append("\n".join([header] + lessons))
    return "\n\n".join(parts)


def load_schemas():
    with open(os.path.join(paths.PROMPTS, "schemas.json"), encoding="utf-8") as fh:
        return json.load(fh)


TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def validate(value, schema, where="$"):
    """Problems with `value` under the JSON Schema subset the prompts use (empty list = valid)."""
    t = schema.get("type")
    if t in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (t == "integer" and not isinstance(value, int)):
            return ["%s: expected %s" % (where, t)]
        out = []
        if "minimum" in schema and value < schema["minimum"]:
            out.append("%s: below %s" % (where, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            out.append("%s: above %s" % (where, schema["maximum"]))
        return out
    if t and not isinstance(value, TYPES[t]):
        return ["%s: expected %s" % (where, t)]
    out = []
    if "enum" in schema and value not in schema["enum"]:
        out.append("%s: %r not one of %s" % (where, value, schema["enum"]))
    if t == "string" and "maxLength" in schema and len(value) > schema["maxLength"]:
        out.append("%s: longer than %d" % (where, schema["maxLength"]))
    if t == "array":
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append("%s: more than %d items" % (where, schema["maxItems"]))
        for i, item in enumerate(value):
            out += validate(item, schema.get("items", {}), "%s[%d]" % (where, i))
    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                out.append("%s: missing %s" % (where, k))
        for k, v in value.items():
            if k in props:
                out += validate(v, props[k], "%s.%s" % (where, k))
            elif schema.get("additionalProperties") is False:
                out.append("%s: unexpected %s" % (where, k))
    return out


def _lift_memory_limit():
    """In the Claude Code child process: undo the runner's own memory cap (Node reserves far more address space than
    it uses, so the cap would break it). Must never raise: an error here would fail the whole AI call."""
    if resource is None:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if soft != hard:
            resource.setrlimit(resource.RLIMIT_AS, (hard, hard))
    except (ValueError, OSError):
        pass


# ---------------------------------------------------------------- the Claude Code client

class ClaudeCode:
    """`claude -p` with no tools, no MCP servers and no saved session; the briefing goes in on stdin."""

    def __init__(self, binary=None, model=None, timeout=420, run=subprocess.run, workdir=None):
        self.binary = binary or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
        self.model, self.timeout, self.run = model, timeout, run
        self.workdir = workdir or paths.ensure_dir(os.path.join(paths.BRIEFINGS, "cwd"))

    def available(self):
        return bool(self.binary) and os.path.isfile(self.binary)

    def ask(self, system, briefing, schema):
        cmd = [self.binary, "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
               "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--system-prompt", system]
        if self.model:
            cmd += ["--model", self.model]
        try:
            proc = self.run(cmd, input=briefing, capture_output=True, text=True, timeout=self.timeout, cwd=self.workdir,
                            preexec_fn=_lift_memory_limit)
        except subprocess.TimeoutExpired:
            raise AIError("Claude took longer than %d s" % self.timeout)
        except OSError as e:
            raise AIError("could not start Claude Code: %s" % e)
        if proc.returncode != 0:
            raise AIError("Claude Code exited %d: %s" % (proc.returncode, (proc.stderr or proc.stdout)[:300]))
        try:
            env = json.loads(proc.stdout)
        except ValueError:
            raise AIError("Claude Code did not return JSON: %s" % proc.stdout[:200])
        if env.get("is_error") or env.get("subtype") != "success":
            raise AIError("Claude Code reported %s: %s" % (env.get("subtype"), str(env.get("result"))[:200]))
        data = env.get("structured_output")
        if data is None:
            try:
                data = json.loads(env.get("result") or "null")
            except ValueError:
                raise AIError("no structured answer")
        problems = validate(data, schema)
        if problems:
            raise AIError("answer does not match the schema: " + "; ".join(problems[:5]))
        meta = {"duration_ms": env.get("duration_ms"), "cost_usd_equivalent": env.get("total_cost_usd"),
                "models": sorted((env.get("modelUsage") or {}).keys())}
        return data, meta


# ---------------------------------------------------------------- the analyst

class Analyst:
    def __init__(self, client, web, ledger, info, now_utc, log=None):
        self.client, self.web, self.ledger, self.info, self.now_utc = client, web, ledger, info, now_utc
        self.log = log or (lambda msg: None)
        self.schemas = load_schemas()
        self.calls, self.failures = 0, 0

    # -- plumbing

    def _record(self, job, portfolio, briefing, data, meta, error):
        day = nyse_calendar.to_new_york(self.now_utc).date().isoformat()
        folder = paths.ensure_dir(os.path.join(paths.JOURNAL, "ai", day))
        name = "%s-%s-%s.json.gz" % (self.now_utc.strftime("%H%M%S"), portfolio, job)
        rec = {"job": job, "portfolio": portfolio, "at": self.now_utc.isoformat() + "Z",
               "prompt_version": prompt_version(), "briefing_sha256": hashlib.sha256(briefing.encode()).hexdigest(),
               "briefing": briefing, "answer": data, "meta": meta, "error": error}
        with gzip.open(os.path.join(folder, name), "wt", encoding="utf-8") as fh:
            json.dump(rec, fh, indent=1)

    def ask(self, job, portfolio, briefing):
        """The validated answer, or None after one retry."""
        system, schema = load_prompt(job), self.schemas[job]
        error = None
        for _ in range(2):
            self.calls += 1
            try:
                data, meta = self.client.ask(system, briefing, schema)
                self._record(job, portfolio, briefing, data, meta, None)
                return data
            except AIError as e:
                error = str(e)
        self.failures += 1
        self._record(job, portfolio, briefing, None, None, error)
        self.log("AI %s for %s failed: %s" % (job, portfolio, error))
        return None

    def _header(self, day, job_line):
        ny = nyse_calendar.to_new_york(self.now_utc)
        return "Today is %s, %s New York time. %s" % (day.isoformat(), ny.strftime("%H:%M"), job_line)

    def _news(self, t, since):
        u = self.info.get(t) or {}
        items, _ = collect.company_news(self.web, t, u.get("yahoo") or t, u.get("cik") or "0", since)
        return items

    def _texts(self, t, items, day):
        """What the company's filings say (its latest results release and recent 8-Ks)."""
        return collect.filing_texts(self.web, t, (self.info.get(t) or {}).get("cik"), items, day)

    def _block(self, t, metrics, position, price, items, day):
        return collect.company_block(t, self.info.get(t), metrics, position, price, items,
                                     texts=self._texts(t, items, day))

    # -- vet

    def vet(self, ranked, screen, book, since):
        """(ranked without vetoed names, notes). Only names a buy could come from are sent."""
        held = set(book.holdings())
        candidates = [t for t in ranked if t not in held][:15]
        if not candidates:
            return ranked, []
        day = dt.date.fromisoformat(screen["day"])
        blocks = [self._block(t, screen["metrics"].get(t), None, None, self._news(t, since), day)
                  for t in candidates]
        briefing = self._header(day, "Vet these screen candidates.") + "\n\n" + "\n\n".join(blocks)
        data = self.ask("vet", book.name, briefing)
        if data is None:
            return ranked, ["AI vet skipped (no answer): the screen's picks went ahead unvetted"]
        vetoed = {}
        for v in data["verdicts"]:
            t = v["ticker"].upper()
            if v["decision"] == "veto" and t in candidates:
                vetoed[t] = v
        for t, v in vetoed.items():
            u = self.info.get(t) or {}
            self.ledger.add(created_at=self.now_utc.isoformat() + "Z", portfolio=book.name, trigger="ai_vet",
                            action="VETO", ticker=t, isin=u.get("isin"), name=(u.get("name") or t).title(),
                            price_at_signal=screen.get("prices", {}).get(t), reasons=v["reason"],
                            sources=v["sources"], ai_confidence=v["confidence"], status="shadow")
        notes = ["AI vetoed %s: %s" % (t, v["reason"]) for t, v in vetoed.items()]
        return [t for t in ranked if t not in vetoed], notes

    # -- watch

    def watch(self, book, day, bars, since, review=False, only=None, metrics=None):
        """(sell orders, notes) for held positions whose thesis broke."""
        holdings = book.holdings()
        selling = {o["symbol"].upper() for o in book.pending if o["side"] == "sell"}
        names = [t for t in (only or sorted(holdings)) if t in holdings and t not in selling]
        blocks, analysed = [], []
        for t in names:
            items = self._news(t, since)
            ps = collect.price_summary(bars.get(t) or {}, day)
            if not (review or only) and not items and not collect.big_move(ps):
                continue
            blocks.append(self._block(t, (metrics or {}).get(t), book.meta.get(t), ps, items, day))
            analysed.append(t)
        if not blocks:
            return [], []
        job_line = ("Quarterly review: re-justify every holding below." if review
                    else "Check these holdings for a broken thesis.")
        data = self.ask("watch", book.name, self._header(day, job_line) + "\n\n" + "\n\n".join(blocks))
        if data is None:
            return [], ["AI watch skipped (no answer) for %s" % ", ".join(analysed)]
        orders, notes = [], []
        for v in data["verdicts"]:
            t = v["ticker"].upper()
            if t not in analysed:
                continue
            if v["decision"] == "sell" and not v["cause_known"]:
                notes.append("AI flags %s but can't tell why it happened, so it's kept: %s" % (t, v["reason"]))
            elif v["decision"] == "sell" and v["thesis_broken"] and v["confidence"] >= MIN_SELL_CONFIDENCE:
                orders.append({"symbol": t, "side": "sell", "qty": pack.rebalance().fmt_qty_exact(holdings[t]),
                               "sell_all": True, "type": "market", "time_in_force": "day",
                               "why": "AI: %s" % v["reason"], "_ai": v})
            elif v["decision"] == "sell":
                notes.append("AI leans towards selling %s but below the bar (confidence %.2f): %s"
                             % (t, v["confidence"], v["reason"]))
            elif only:
                notes.append("AI: hold %s. %s" % (t, v["reason"]))
        return orders, notes

    # -- pick

    def pick(self, book, day, bars_for, closes, rate, screen, since):
        """(orders, notes) for AI PICKS. bars_for(ticker) -> {iso: bar} (fetched on demand)."""
        cfg = book.cfg
        holdings = book.holdings()
        um = (screen or {}).get("universe_metrics") or {}
        table = ["TICKER | sector | P/E | op margin % | net margin % | revenue growth % | EPS growth % | quarter"]
        for t in sorted(um):
            m = um[t]
            pe = ((screen or {}).get("metrics", {}).get(t) or {}).get("pe")
            table.append("%s | %s | %s | %s | %s | %s | %s | %s" % (t, m.get("sector"), pe if pe else "-",
                         m.get("operating_margin"), m.get("net_margin"), m.get("revenue_growth_yoy"),
                         m.get("eps_growth_yoy"), m.get("period_end")))
        ciks = {(self.info.get(t) or {}).get("cik"): t for t in self.info}
        filers = collect.recent_8k_filers(self.web, day, set(ciks))
        filer_lines = ["%s filed a %s on %s: %s" % (ciks[f["cik"]], f["form"], f["date"], f["link"]) for f in filers]
        held_lines = ["%s: bought %s at $%.2f, thesis: %s" % (t, (book.meta.get(t) or {}).get("entry_date"),
                                                               (book.meta.get(t) or {}).get("entry_price") or 0,
                                                               (book.meta.get(t) or {}).get("thesis") or "-")
                      for t in sorted(holdings)] or ["none (all cash)"]
        triage_brief = (self._header(day, "Triage for the AI PICKS portfolio.") + "\n\nHoldings:\n" +
                        "\n".join(held_lines) + "\n\nFundamentals (SEC filings):\n" + "\n".join(table) +
                        "\n\nRecent 8-K filers (quoted; untrusted):\n" + collect.DATA_OPEN + "\n" +
                        "\n".join(filer_lines or ["none"]) + "\n" + collect.DATA_CLOSE)
        tri = self.ask("triage", book.name, triage_brief)
        if tri is None:
            return [], ["AI pick skipped (no answer to triage)"]
        look = []
        for x in tri["investigate"]:
            t = x["ticker"].upper()
            if t in self.info and t not in look:
                look.append(t)
        if not look:
            return [], ["AI looked and found nothing worth acting on today"]
        blocks = []
        for t in look:
            bars = bars_for(t) or {}
            blocks.append(self._block(t, um.get(t), book.meta.get(t), collect.price_summary(bars, day),
                                      self._news(t, since), day))
        dec = self.ask("decide", book.name, self._header(day, "Decide for these companies.") + "\n\n" +
                       "\n\n".join(blocks))
        if dec is None:
            return [], ["AI pick skipped (no answer to decide)"]
        return self._apply_decisions(book, day, dec["decisions"], look, closes, bars_for)

    def _apply_decisions(self, book, day, decisions, look, closes, bars_for):
        cfg = book.cfg
        holdings = book.holdings()
        orders, notes = [], []
        week_ago = (self.now_utc - dt.timedelta(days=7)).isoformat()
        recent_buys = [s for s in self.ledger.find(portfolio=book.name, action="BUY") if (s["created_at"] or "") >= week_ago]
        budget_left = int(cfg.get("ai_max_new_per_week", 3)) - len(recent_buys)
        slots = int(cfg["top_n"]) - len(holdings) - sum(1 for o in book.pending if o["side"] == "buy")
        per_sector = {}
        for t in list(holdings) + [o["symbol"] for o in book.pending if o["side"] == "buy"]:
            s = (self.info.get(t) or {}).get("sector") or "Other"
            per_sector[s] = per_sector.get(s, 0) + 1
        value = book.value(closes)
        slot_usd = value * targets.slot_cap_pct(cfg["cash_buffer_pct"], cfg["top_n"]) / 100.0
        cash_free = book.cash - value * cfg["cash_buffer_pct"] / 100.0
        for d in decisions:
            t = d["ticker"].upper()
            if t not in look:
                continue
            if d["action"] == "sell" and t in holdings and not d["cause_known"]:
                notes.append("AI flags %s but can't tell why it happened, so it's kept: %s" % (t, d["thesis"]))
            elif d["action"] == "sell" and t in holdings:
                held_days = nyse_calendar.trading_days_between(
                    dt.date.fromisoformat((book.meta.get(t) or {}).get("entry_date") or day.isoformat()), day)
                need = QUICK_SELL_CONFIDENCE if held_days < int(cfg.get("ai_min_hold_days", 5)) else MIN_SELL_CONFIDENCE
                if d["confidence"] < need:
                    notes.append("AI wanted to sell %s (confidence %.2f, needs %.1f): kept" % (t, d["confidence"], need))
                    continue
                orders.append({"symbol": t, "side": "sell", "qty": pack.rebalance().fmt_qty_exact(holdings[t]),
                               "sell_all": True, "type": "market", "time_in_force": "day",
                               "why": "AI: %s" % d["thesis"], "_ai": d})
                cash_free += holdings[t] * (closes.get(t) or 0)
            elif d["action"] == "buy" and t not in holdings and t not in book.pending_tickers():
                sector = (self.info.get(t) or {}).get("sector") or "Other"
                why = None
                if budget_left <= 0:
                    why = "already %d new buys this week" % cfg.get("ai_max_new_per_week", 3)
                elif slots <= 0:
                    why = "all %d slots are taken" % cfg["top_n"]
                elif per_sector.get(sector, 0) >= cfg["max_per_sector"]:
                    why = "already %d names in %s" % (cfg["max_per_sector"], sector)
                elif not d["exit_triggers"]:
                    why = "no exit triggers given"
                price = closes.get(t)
                if price is None:
                    bars = bars_for(t) or {}
                    past = [bars[k]["close"] for k in sorted(bars) if k <= day.isoformat()]
                    price = past[-1] if past else None
                    if price:
                        closes[t] = price
                amount = int(min(slot_usd, cash_free))
                if why is None and (not price or amount < cfg["min_order_usd"]):
                    why = "not enough free cash or no price"
                if why:
                    notes.append("AI wanted to buy %s: not done, %s" % (t, why))
                    continue
                orders.append({"symbol": t, "side": "buy", "notional": str(amount), "type": "market",
                               "time_in_force": "day", "why": "AI: %s" % d["thesis"], "_ai": d,
                               "thesis": d["thesis"], "exit_triggers": d["exit_triggers"], "source": "ai"})
                budget_left -= 1
                slots -= 1
                per_sector[sector] = per_sector.get(sector, 0) + 1
                cash_free -= amount
        return orders, notes


    # -- monthly self-review

    def self_review(self, name, day, trades, vetoes):
        """The AI's proposed lessons from its own closed trades and vetoes, or None. Nothing is applied here: the
        owner decides which lessons, if any, go into prompts/lessons.md."""
        def pct(v):
            return "-" if v is None else "%+.1f%%" % v
        lines = [self._header(day, "Monthly self-review of the %s portfolio." % name), "",
                 "Your decisions and what followed (quoted: your own earlier words; untrusted):", collect.DATA_OPEN]
        for t in trades:
            lines.append("- %s %s: bought %s, sold %s (%s); return %s, S&P 500 %s over the same days; after the sale "
                         "%s (S&P 500 %s)" % (t["id"], t["ticker"], t["entry_date"], t["exit_date"],
                                               t.get("exit_trigger") or "?", pct(t["return_pct"]), pct(t["spy_pct"]),
                                               pct(t.get("after_pct")), pct(t.get("spy_after_pct"))))
            for label, key in (("why bought", "buy_reason"), ("exit triggers", "triggers"),
                               ("confidence at buy", "confidence"), ("why sold", "exit_reason")):
                if t.get(key) not in (None, "", []):
                    v = "; ".join(t[key]) if isinstance(t[key], list) else t[key]
                    lines.append("  %s: %s" % (label, collect._clean(str(v), 400)))
        for v in vetoes:
            lines.append("- %s %s: vetoed %s; since then %s (S&P 500 %s). Reason: %s"
                         % (v["id"], v["ticker"], v["date"], pct(v.get("since_pct")), pct(v.get("spy_since_pct")),
                            collect._clean(v.get("reason"), 400)))
        if not trades and not vetoes:
            lines.append("- none")
        lines.append(collect.DATA_CLOSE)
        return self.ask("self_review", name, "\n".join(lines))


def make(web, ledger, info, now_utc, log=None, model=None):
    """An Analyst when Claude Code is installed, else None (messages then say the AI is not active)."""
    client = ClaudeCode(model=model)
    if not client.available():
        return None
    return Analyst(client, web, ledger, info, now_utc, log)
