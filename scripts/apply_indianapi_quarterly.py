"""Make IndianAPI the source of record for India QUARTERLY results wherever it has them; BSE/NSE rows stay where it has none.

Decision (user, 2026-10-10): IndianAPI's numbers are normalised (Screener-style: comparable sales / operating profit, bonus-adjusted
EPS), BSE/NSE filing values are literal. Where IndianAPI has a quarter it replaces the P&L columns of quarterly_data and the row is
tagged source='indianapi'; originals are archived in quarterly_data_original first (rollback = copy them back).

Per stock: only status 'loaded' / 'unchecked' in indianapi.db (the 'held_out' ones disagreed with BSE revenue - identity doubtful).
Bank/NBFC layout: net profit, PBT, tax % and EPS are taken. IndianAPI's bank 'Revenue' is taken too, but only to FILL quarters that have
no revenue, and only for a stock whose already-filed quarters match IndianAPI's Revenue (>= 2 overlapping quarters, all within 2%), so
one stock never mixes two definitions. 'Financing Profit' is never taken (not our pre-provision profit).
Never touched: March ANNUAL rows (MoneyControl, quarter_label '... annual') - a quarter that would land on one is skipped, the same
key-collision that once overwrote March quarters with annual figures.

    docker compose exec -T -w /app -e PYTHONPATH=/app app python scripts/apply_indianapi_quarterly.py [--apply] [--limit N]
Without --apply it only counts.

--period YYYY-MM-DD (used by the post-results refresh): write ONLY that quarter, nothing older or newer, and leave a quarter alone when its net
profit disagrees with the filing already stored for it (another basis): one quarter at a time, never a history rewrite."""
import argparse
import collections
import sqlite3
import sys
from datetime import date, timedelta

from app.db import DATA_DIR
from app.ingestion.base import safe_growth_pct

STD = {"Sales": "revenue_cr", "Operating Profit": "operating_profit_cr", "OPM %": "opm_pct", "Other Income": "other_income_cr",
       "Interest": "finance_cost_cr", "Profit before tax": "pbt_cr", "Tax %": "tax_pct", "Net Profit": "net_profit_cr", "EPS in Rs": "eps"}
BANK = {"Profit before tax": "pbt_cr", "Tax %": "tax_pct", "Net Profit": "net_profit_cr", "EPS in Rs": "eps"}
BANK_REV = {**BANK, "Revenue": "revenue_cr"}


def bank_revenue_matches(ia, m, sym: str, metric: str = "Revenue", col: str = "revenue_cr") -> bool:
    """True when the figure we already hold for this bank/NBFC (from the filings) agrees with IndianAPI's `metric` on every quarter both
    have (at least two, each within 2%), i.e. IndianAPI uses the same definition, so it can fill the quarters that have none."""
    iav = {r["period_end"]: r["value"] for r in ia.execute(
        "SELECT period_end, value FROM ia_fact WHERE symbol=? AND freq='Q' AND statement='PL' AND metric=? AND value IS NOT NULL", (sym, metric))}
    pairs = [(r[col], iav[r["period_end_date"]]) for r in m.execute(
        f"SELECT period_end_date, {col} FROM quarterly_data WHERE symbol=? AND {col} IS NOT NULL AND quarter_label NOT LIKE '%annual%'", (sym,))
        if r["period_end_date"] in iav]
    return len(pairs) >= 2 and all(abs(a - b) <= 0.02 * max(abs(b), 1e-9) for a, b in pairs)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--symbols", default="", help="comma-separated, e.g. NSE:TCS,NSE:INFY (default: every stock)")
    ap.add_argument("--period", default="", help="only this quarter end (YYYY-MM-DD)")
    ap.add_argument("--missing-only", action="store_true", help="also takes stocks the basis check marked recent_ok (IndianAPI on another basis than the filings), but ONLY inserts a quarter that has no row at all (use with --period); never changes a stored row")
    ap.add_argument("--revenue-only", action="store_true", help="banks/NBFCs only: fill empty revenue (and its growth) and other income from IndianAPI where the definition is verified per stock; touch nothing else")
    a = ap.parse_args()
    only = {("NSE:" + x if ":" not in x else x) for x in a.symbols.split(",") if x.strip()} if getattr(a, "symbols", "") else None
    ia = sqlite3.connect(f"file:{DATA_DIR}/indianapi.db?mode=ro", uri=True)
    ia.row_factory = sqlite3.Row
    m = sqlite3.connect(f"{DATA_DIR}/market.db", timeout=120)
    m.row_factory = sqlite3.Row
    if a.apply:
        m.execute("CREATE TABLE IF NOT EXISTS quarterly_data_original AS SELECT *, CURRENT_TIMESTAMP AS archived_at FROM quarterly_data WHERE 0")
        m.commit()
    stocks = ia.execute("SELECT symbol, layout, status FROM ia_stock WHERE status IN ('loaded','unchecked') ORDER BY symbol").fetchall()
    known = {r[0] for r in m.execute("SELECT symbol FROM stocks WHERE market='IN'")}
    stocks = [s for s in stocks if s["symbol"] in known]
    try:  # a stock the basis gate reverted (IndianAPI on another basis than the filings) stays on BSE/NSE data
        reverted = {r[0] for r in m.execute("SELECT symbol FROM ia_basis_status WHERE status IN (" + ("'reverted'" if a.missing_only else "'reverted','recent_ok'") + ")")}  # recent_ok: annual only, see apply_indianapi_recent.py
    except sqlite3.OperationalError:
        reverted = set()
    stocks = [s for s in stocks if s["symbol"] not in reverted]
    if only:
        stocks = [s for s in stocks if s["symbol"] in only]
    if a.limit:
        stocks = stocks[:a.limit]
    tally = collections.Counter()
    filled: list[list] = []   # --revenue-only rollback list: [symbol, quarter end, column] of every value written
    if a.revenue_only:
        stocks = [s for s in stocks if s["layout"] == "bank"]
    for i, s in enumerate(stocks, 1):
        sym, cols = s["symbol"], (BANK if s["layout"] == "bank" else STD)
        if a.revenue_only:
            existing = {r["period_end_date"]: r for r in m.execute("SELECT * FROM quarterly_data WHERE symbol=?", (sym,))}
            for metric, col, label in (("Revenue", "revenue_cr", "revenue"), ("Other Income", "other_income_cr", "other income")):
                if not bank_revenue_matches(ia, m, sym, metric, col):
                    tally[f"bank: {label} skipped, definition not verified"] += 1
                    continue
                vals_by_p = {r["period_end"]: r["value"] for r in ia.execute(
                    "SELECT period_end, value FROM ia_fact WHERE symbol=? AND freq='Q' AND statement='PL' AND metric=? AND value IS NOT NULL", (sym, metric))}
                for p, v in sorted(vals_by_p.items()):
                    ex = existing.get(p)
                    if ex is None or "annual" in (ex["quarter_label"] or "").lower() or ex[col] is not None or (a.period and p != a.period):
                        continue
                    g = None
                    if col == "revenue_cr":
                        prior = next((x for k, x in vals_by_p.items() if abs((date.fromisoformat(k) - (date.fromisoformat(p) - timedelta(days=365))).days) <= 10), None)
                        g = safe_growth_pct(v, prior) if prior else None
                    tally[f"{label} filled"] += 1
                    if a.apply:
                        if col == "revenue_cr":
                            m.execute("UPDATE quarterly_data SET revenue_cr=?, revenue_growth_pct=COALESCE(revenue_growth_pct, ?) WHERE symbol=? AND period_end_date=?", (v, g, sym, p))
                        else:
                            m.execute(f"UPDATE quarterly_data SET {col}=? WHERE symbol=? AND period_end_date=?", (v, sym, p))
                        filled.append([sym, p, col])
            continue
        if s["layout"] == "bank":
            if bank_revenue_matches(ia, m, sym):
                cols = BANK_REV
            else:
                tally["bank: revenue not taken (no matching filed quarters to verify the definition)"] += 1
        per: dict[str, dict] = collections.defaultdict(dict)
        for r in ia.execute("SELECT period_end, metric, value FROM ia_fact WHERE symbol=? AND freq='Q' AND statement='PL'", (sym,)):
            if r["metric"] in cols and r["value"] is not None:
                per[r["period_end"]][cols[r["metric"]]] = r["value"]
        existing = {r["period_end_date"]: r for r in m.execute("SELECT * FROM quarterly_data WHERE symbol=?", (sym,))}
        sales = {p: v["revenue_cr"] for p, v in per.items() if "revenue_cr" in v}
        for p, vals in sorted(per.items()):
            if not vals or (a.period and p != a.period):
                continue
            ex = existing.get(p)
            if a.missing_only and ex is not None:
                tally["skipped: quarter already stored (missing-only)"] += 1
                continue
            if cols is BANK_REV and ex is not None and ex["revenue_cr"] is not None:
                vals.pop("revenue_cr", None)   # banks: IndianAPI revenue only fills a gap, never replaces a filed value
            if ex is not None and "annual" in (ex["quarter_label"] or "").lower():
                tally["skipped: key held by an annual row"] += 1
                continue
            if a.period and ex is not None and ex["source"] != "indianapi" and ex["net_profit_cr"] is not None and vals.get("net_profit_cr") is not None \
                    and abs(vals["net_profit_cr"] - ex["net_profit_cr"]) > 0.02 * max(abs(ex["net_profit_cr"]), 1e-9) + 0.6:
                tally["skipped: net profit differs from the stored filing (another basis)"] += 1
                continue
            if "revenue_cr" in vals:  # growth on the IndianAPI basis, from IndianAPI's own prior-year quarter
                prior = next((v for k, v in sales.items() if abs((date.fromisoformat(k) - (date.fromisoformat(p) - timedelta(days=365))).days) <= 10), None)
                g = safe_growth_pct(vals["revenue_cr"], prior) if prior else None
                if g is not None:
                    vals["revenue_growth_pct"] = g
            if ex is None:
                tally["insert (older/missing quarter)"] += 1
                if a.apply:
                    cs = ["symbol", "period_end_date", "quarter_label", "source", *vals]
                    m.execute(f"INSERT INTO quarterly_data ({', '.join(cs)}) VALUES ({', '.join('?' * len(cs))})", [sym, p, f"Q ending {p}", "indianapi", *vals.values()])
                continue
            changed = any(ex[c] is None or abs((ex[c] or 0) - v) > 1e-9 for c, v in vals.items())
            tally["update (value changed)" if changed else "update (identical)"] += 1
            if a.apply:
                if not m.execute("SELECT 1 FROM quarterly_data_original WHERE symbol=? AND period_end_date=?", (sym, p)).fetchone() and ex["source"] != "indianapi":
                    m.execute("INSERT INTO quarterly_data_original SELECT *, CURRENT_TIMESTAMP FROM quarterly_data WHERE symbol=? AND period_end_date=?", (sym, p))
                sets = ", ".join(f"{c}=?" for c in vals)
                m.execute(f"UPDATE quarterly_data SET {sets}, source='indianapi' WHERE symbol=? AND period_end_date=?", [*vals.values(), sym, p])
        if a.apply and i % 100 == 0:
            m.commit()
            print(f"{i}/{len(stocks)}", flush=True)
    if a.apply:
        m.commit()
        if filled:   # rollback = set the listed column back to NULL for each [symbol, quarter end, column] (they were empty before)
            import json
            path = f"{DATA_DIR}/revenue_fill_{date.today().isoformat()}.json"
            json.dump(filled, open(path, "w"))
            print("rollback list:", path)
    print(("APPLIED" if a.apply else "DRY RUN"), len(stocks), "stocks")
    for k, v in tally.most_common():
        print(f"  {k:40}{v:8}")


if __name__ == "__main__":
    sys.exit(main())
