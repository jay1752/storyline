"""Tenetfolio's own fundamentals, rendered as text for the TradingAgents analysts (the Platform admin "Trading agents" tab).

Read-only, India only: quarterly_data and annual_data hold one source's figures in INR crore, and the US rows use other units, so a US ticker
answers "not found" rather than guessing. Every statement is cut by the date it would have been public (a quarter ~45 days after it ends, a
financial year ~90 days after, the SEBI deadlines), so a run dated in the past never sees results announced after that date; where
results_calendar holds the real announcement date, that date replaces the 45-day wait. A run dated today (or within a week) sees everything
held, since whatever is in the database has been announced. The snapshot of today's ratios (stock_metrics) follows the same rule."""
from datetime import date, timedelta

QUARTER_LAG_DAYS = 45
YEAR_LAG_DAYS = 90
SNAPSHOT_MAX_AGE_DAYS = 7
MAX_QUARTERS = 8
MAX_YEARS = 5


def resolve_symbol(conn, ticker: str) -> str | None:
    """RELIANCE.NS / NSE:RELIANCE / RELIANCE -> the NSE symbol Tenetfolio stores (NSE:RELIANCE), or None when it is not an India stock we hold."""
    t = (ticker or "").strip().upper()
    if not t or t.endswith(".BO"):   # Tenetfolio holds NSE symbols only; a BSE code cannot be mapped to one
        return None
    if t.startswith("NSE:"):
        t = t[4:]
    elif ":" in t:
        return None
    if t.endswith(".NS"):
        t = t[:-3]
    row = conn.execute("SELECT symbol FROM stocks WHERE symbol = ? AND market = 'IN'", (f"NSE:{t}",)).fetchone()
    return row["symbol"] if row else None


def _as_of(as_of: str | None) -> date:
    try:
        return date.fromisoformat(as_of) if as_of else date.today()
    except ValueError:
        return date.today()


def _num(v, nd=1, pct=False) -> str:
    if v is None:
        return "n/a"
    s = f"{v:,.{nd}f}"
    return s + "%" if pct else s


def _table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def _is_live(as_of: date) -> bool:
    return (date.today() - as_of).days <= SNAPSHOT_MAX_AGE_DAYS


def _quarters(conn, symbol: str, cutoff: date) -> list:
    if _is_live(cutoff):  # everything held has been announced
        rows = conn.execute("SELECT * FROM quarterly_data WHERE symbol = ? ORDER BY period_end_date DESC LIMIT ?", (symbol, MAX_QUARTERS)).fetchall()
    else:
        # public by the cutoff when it ended 45+ days before, or when its results meeting (found in the calendar, within 75 days of the quarter end)
        # had already happened and the figures were loaded
        rows = conn.execute(
            "SELECT * FROM quarterly_data q WHERE q.symbol = ? AND q.period_end_date <= ? AND (q.period_end_date <= ? OR EXISTS ("
            "  SELECT 1 FROM results_calendar c WHERE c.symbol = q.symbol AND c.status = 'refreshed' AND c.purpose LIKE '%Result%' "
            "  AND c.event_date > q.period_end_date AND c.event_date <= ? AND c.event_date <= date(q.period_end_date, '+75 days'))) "
            "ORDER BY q.period_end_date DESC LIMIT ?",
            (symbol, cutoff.isoformat(), (cutoff - timedelta(days=QUARTER_LAG_DAYS)).isoformat(), cutoff.isoformat(), MAX_QUARTERS),
        ).fetchall()
    return list(reversed(rows))


def _years(conn, symbol: str, cutoff: date) -> list:
    if _is_live(cutoff):
        rows = conn.execute("SELECT * FROM annual_data WHERE symbol = ? ORDER BY period_end_date DESC LIMIT ?", (symbol, MAX_YEARS)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM annual_data WHERE symbol = ? AND period_end_date <= ? ORDER BY period_end_date DESC LIMIT ?",
            (symbol, (cutoff - timedelta(days=YEAR_LAG_DAYS)).isoformat(), MAX_YEARS),
        ).fetchall()
    return list(reversed(rows))


def _header(conn, symbol: str, title: str, as_of: date, extra: str = "") -> str:
    s = conn.execute("SELECT name, sector, cap_tier FROM stocks WHERE symbol = ?", (symbol,)).fetchone()
    cap = f", {s['cap_tier']} cap" if s["cap_tier"] else ""
    return (f"# {title}: {s['name']} ({symbol})\nSource: Tenetfolio (IndianAPI statements, consolidated; exchange filings). "
            f"Sector {s['sector']}{cap}. Figures in INR crore unless stated. Only results public by {as_of.isoformat()} are shown. "
            f"Net profit is the consolidated figure before minority interest (as on Screener); EPS is per share for the company's own shareholders, "
            f"so net profit divided by shares can exceed EPS times shares where minorities are large (Reliance, for one).{extra}\n")


def _income(conn, symbol: str, freq: str, as_of: date) -> tuple[str, str | None]:
    if freq == "annual":
        rows = _years(conn, symbol, as_of)
        label = "Fiscal year ending"
    else:
        rows = _quarters(conn, symbol, as_of)
        label = "Quarter ending"
    if not rows:
        return "", None
    body = _table(
        [label, "Revenue", "Operating profit", "OPM %", "Other income", "PBT", "Net profit", "EPS"],
        [[r["period_end_date"], _num(r["revenue_cr"], 0), _num(r["operating_profit_cr"], 0), _num(r["opm_pct"], 1), _num(r["other_income_cr"], 0),
          _num(r["pbt_cr"], 0), _num(r["net_profit_cr"], 0), _num(r["eps"], 2)] for r in rows])
    return _header(conn, symbol, f"Income statement ({freq})", as_of) + "\n" + body + "\n", rows[-1]["period_end_date"]


def _balance(conn, symbol: str, as_of: date) -> tuple[str, str | None]:
    rows = _years(conn, symbol, as_of)
    if not rows:
        return "", None
    body = _table(
        ["Fiscal year ending", "Equity capital", "Reserves", "Borrowings", "Other liabilities", "Total liabilities", "Fixed assets", "Investments", "Total assets"],
        [[r["period_end_date"], _num(r["equity_capital_cr"], 0), _num(r["reserves_cr"], 0), _num(r["borrowings_cr"], 0), _num(r["other_liabilities_cr"], 0),
          _num(r["total_liabilities_cr"], 0), _num(r["fixed_assets_cr"], 0), _num(r["investments_cr"], 0), _num(r["total_assets_cr"], 0)] for r in rows])
    return _header(conn, symbol, "Balance sheet (annual)", as_of) + "\n" + body + "\n", rows[-1]["period_end_date"]


def _cashflow(conn, symbol: str, as_of: date) -> tuple[str, str | None]:
    rows = _years(conn, symbol, as_of)
    if not rows:
        return "", None
    body = _table(
        ["Fiscal year ending", "Operating cash flow", "Investing", "Financing", "Net cash flow", "Free cash flow", "CFO / operating profit"],
        [[r["period_end_date"], _num(r["cfo_cr"], 0), _num(r["cfi_cr"], 0), _num(r["cff_cr"], 0), _num(r["net_cash_flow_cr"], 0), _num(r["fcf_cr"], 0),
          _num(r["cfo_to_op"], 2)] for r in rows])
    return _header(conn, symbol, "Cash flow (annual)", as_of) + "\n" + body + "\n", rows[-1]["period_end_date"]


def _overview(conn, symbol: str, as_of: date) -> tuple[str, str | None]:
    qs = _quarters(conn, symbol, as_of)
    yrs = _years(conn, symbol, as_of)
    if not qs and not yrs:
        return "", None
    latest = qs[-1] if qs else None
    out = [_header(conn, symbol, "Company fundamentals", as_of)]
    if latest:
        shareholding = (f"promoters {_num(latest['promoter_pct'], 1, True)} (pledged {_num(latest['promoter_pledge_pct'], 1, True)} of their holding), "
                        f"FII {_num(latest['fii_pct'], 1, True)}, DII {_num(latest['dii_pct'], 1, True)}")
        out.append(f"Latest result in this data: quarter ended {latest['period_end_date']}. Shareholding then: {shareholding}.")
        if latest["total_debt_cr"] is not None or latest["cash_cr"] is not None:
            out.append(f"Debt {_num(latest['total_debt_cr'], 0)}, cash {_num(latest['cash_cr'], 0)}, net debt {_num(latest['net_debt_cr'], 0)}, "
                       f"book value per share {_num(latest['book_value_per_share'], 1)}.")
    if len(qs) >= 5:  # year-on-year change of the latest quarter, the comparison Indian results are read by
        prev = next((q for q in qs if q["period_end_date"][5:] == latest["period_end_date"][5:] and q["period_end_date"] < latest["period_end_date"]), None)
        if prev and prev["revenue_cr"] and prev["net_profit_cr"] and prev["net_profit_cr"] > 0:
            out.append(f"Year on year, quarter ended {latest['period_end_date']}: revenue {(latest['revenue_cr'] / prev['revenue_cr'] - 1) * 100:+.1f}%, "
                       f"net profit {(latest['net_profit_cr'] / prev['net_profit_cr'] - 1) * 100:+.1f}%.")
    if yrs:
        y = yrs[-1]
        out.append(f"Latest fiscal year in this data: {y['period_end_date']}. Revenue {_num(y['revenue_cr'], 0)}, net profit {_num(y['net_profit_cr'], 0)}, "
                   f"ROCE {_num(y['roce_pct'], 1, True)}, ROE {_num(y['roe_pct'], 1, True)}, dividend payout {_num(y['dividend_payout_pct'], 1, True)}.")
    snap_fresh = _is_live(as_of)
    m = conn.execute("SELECT * FROM stock_metrics WHERE symbol = ?", (symbol,)).fetchone() if snap_fresh else None
    if m:
        out.append(f"Today's ratios: price {_num(m['price'], 2)}, P/E {_num(m['pe'], 1)} (3-year range {_num(m['pe_low'], 1)} to {_num(m['pe_high'], 1)}), "
                   f"market cap {_num(m['mcap'], 0)} crore, ROCE {_num(m['roce'], 1, True)}, debt/equity {_num(m['de'], 2)}, "
                   f"3-year sales CAGR {_num(m['sales_cagr_3y'], 1, True)}.")
    elif not snap_fresh:
        out.append("Today's valuation ratios are not shown: this run is dated in the past, and a current P/E would not have been known then.")
    out.append("")
    if qs:
        out.append(_table(["Quarter ending", "Revenue", "Net profit", "OPM %", "EPS"],
                          [[q["period_end_date"], _num(q["revenue_cr"], 0), _num(q["net_profit_cr"], 0), _num(q["opm_pct"], 1), _num(q["eps"], 2)] for q in qs[-4:]]))
    return "\n".join(out) + "\n", latest["period_end_date"] if latest else yrs[-1]["period_end_date"]


DOC_EXCERPT_CHARS = 3000
_PERSONAL = ("The user's own investment rules", "The user's position")


def dossier_for_analysts(dossier: str) -> str:
    """A Deep research dossier trimmed to what the trading analysts need: every structured source whole, each long document (call transcripts, filings)
    cut to a short excerpt, and the blocks about one user's own rules or position left out."""
    import re
    out = []
    for block in re.split(r"\n\n(?=\[S\d+\] )", dossier or ""):
        head = block.split("\n", 1)[0]
        if any(p in head for p in _PERSONAL):
            continue
        if "document text" in head and len(block) > DOC_EXCERPT_CHARS:
            block = block[:DOC_EXCERPT_CHARS].rstrip() + "\n[... the document continues; the full text was read for the Deep research report]"
        out.append(block)
    return "\n\n".join(out)


def render(conn, kind: str, ticker: str, as_of: str | None = None, freq: str = "quarterly") -> dict:
    """{"found": bool, "text": str, "latest_period": str|None, "symbol": str|None}. `kind`: fundamentals | income | balance | cashflow."""
    symbol = resolve_symbol(conn, ticker)
    if not symbol:
        return {"found": False, "text": "", "latest_period": None, "symbol": None}
    d = _as_of(as_of)
    if kind == "fundamentals":
        text, latest = _overview(conn, symbol, d)
    elif kind == "income":
        text, latest = _income(conn, symbol, "annual" if freq == "annual" else "quarterly", d)
    elif kind == "balance":
        text, latest = _balance(conn, symbol, d)
    elif kind == "cashflow":
        text, latest = _cashflow(conn, symbol, d)
    else:
        return {"found": False, "text": "", "latest_period": None, "symbol": symbol}
    return {"found": bool(text), "text": text, "latest_period": latest, "symbol": symbol}
