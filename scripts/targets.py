"""Portfolio rules: which of the screen's passing stocks to hold. Shared by live trading and the backtest.

- one share class per company (GOOGL or GOOG, never both); a class already held is preferred, to avoid churn;
- a current holding stays while it still passes the screen and ranks in the top `keep_rank` (hold-buffer);
- the remaining slots are filled from the top of the ranking;
- at most `max_per_sector` names per sector;
- `top_n` slots, equal weight; slots nobody fills stay cash (see slot_cap_pct).
"""


def choose(ranked, held, info, top_n=10, keep_rank=20, max_per_sector=3):
    """ranked: passing tickers, best first. held: tickers held now. info: {ticker: {"cik", "sector"}}.
    Returns (chosen tickers in rank order, notes)."""
    held = set(held or ())
    notes = []
    dedup, by_cik = [], {}
    for t in ranked:
        cik = (info.get(t) or {}).get("cik") or t
        if cik in by_cik:
            other = by_cik[cik]
            if t in held and other not in held:
                dedup[dedup.index(other)] = t
                by_cik[cik] = t
                notes.append("%s kept instead of %s: same company, already held" % (t, other))
            else:
                notes.append("%s skipped: same company as %s" % (t, other))
            continue
        by_cik[cik] = t
        dedup.append(t)
    rank = {t: i for i, t in enumerate(dedup)}
    chosen, per_sector = [], {}

    def take(t):
        sector = (info.get(t) or {}).get("sector") or "Other"
        if per_sector.get(sector, 0) >= max_per_sector:
            notes.append("%s skipped: already %d names in %s" % (t, max_per_sector, sector))
            return
        chosen.append(t)
        per_sector[sector] = per_sector.get(sector, 0) + 1

    for t in dedup[:keep_rank]:                    # 1. holdings that still qualify
        if t in held and len(chosen) < top_n:
            take(t)
    for t in dedup:                                # 2. fill from the top
        if len(chosen) >= top_n:
            break
        if t not in chosen:
            take(t)
    chosen.sort(key=rank.get)
    if len(chosen) < top_n:
        notes.append("only %d of %d slots filled; the rest stays cash" % (len(chosen), top_n))
    return chosen, notes


def slot_cap_pct(cash_buffer_pct, top_n):
    """Per-name cap that makes the pack's rebalance.plan() give every name one equal slot and leave unfilled
    slots in cash (plan() otherwise spreads the whole sleeve over however many names there are)."""
    return (100.0 - float(cash_buffer_pct)) / float(top_n)


def weights(chosen):
    return {t: 1.0 for t in chosen}
