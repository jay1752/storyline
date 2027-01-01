"""New quarters for US stocks, from SEC filings, as a daily job.

The full SEC load (sec_edgar_source.py) was run by hand and rewrites a stock's whole history. This job only ADDS quarters: for each US stock
whose next quarter should be out by now, it reads the company's SEC facts, works the quarters out with the same parser (into a scratch
in-memory table), and stores only the quarters newer than the latest one we hold. Rows already stored are never rewritten, so figures
filled from elsewhere (scripts/fill_us_gaps_yahoo.py) stay as they are.

Who is checked: a stock is due once its latest quarter ended DUE_DAYS ago or more (the next quarter has ended and the first filers have
reported). A due stock that had no new quarter is looked at again after a few days, not daily: stocks someone tracks after 1 day, the rest
after 3, and stocks with nothing new for over a year, or with no quarters at all, after 30 (us_results_checks keeps the last look).
Foreign companies that file no 10-Q (source yahoo_adr) are not handled here: scripts/fill_adr_yahoo.py fills those."""
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

import requests

from app.ingestion.base import DataSource
from app.ingestion.sec_edgar_source import CIK_OVERRIDES, FACTS_URL, RATE_LIMIT_SECONDS, SecEdgarSource

DUE_DAYS = 100        # a quarter is ~91 days; the first 10-Qs come ~3 weeks after the quarter ends
RECHECK_TRACKED = 1   # days before a due stock with nothing new is looked at again
RECHECK = 3
RECHECK_DORMANT = 30  # latest quarter over a year old, or no quarters at all
DORMANT_DAYS = 400
MAX_SECONDS = 3 * 3600  # one run never holds a worker for longer; the rest is picked up the next day

CHECKS_SQL = "CREATE TABLE IF NOT EXISTS us_results_checks (symbol TEXT PRIMARY KEY, checked_at TEXT NOT NULL, found_at TEXT)"


def _scratch(conn) -> sqlite3.Connection:
    """An empty in-memory quarterly_data with the live table's exact definition, for the parser to write into."""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    for r in conn.execute("SELECT sql FROM sqlite_master WHERE tbl_name = 'quarterly_data' AND sql IS NOT NULL ORDER BY type = 'table' DESC"):
        mem.execute(r[0].replace("REFERENCES stocks(symbol)", ""))
    return mem


def candidates(conn, tracked: set, today: date | None = None) -> list[str]:
    """US stocks to look at now, in order: tracked first, then never looked at, then the longest since the last look."""
    today = today or date.today()
    conn.execute(CHECKS_SQL)
    rows = conn.execute(
        """SELECT s.symbol, q.latest, q.has_sec, q.n, c.checked_at FROM stocks s
           LEFT JOIN (SELECT symbol, MAX(period_end_date) latest, MAX(source = 'sec_edgar') has_sec, COUNT(*) n
                      FROM quarterly_data WHERE source != 'mock' GROUP BY symbol) q ON q.symbol = s.symbol
           LEFT JOIN us_results_checks c ON c.symbol = s.symbol
           WHERE s.market = 'US'""").fetchall()
    out = []
    for r in rows:
        sym, latest, checked = r["symbol"], r["latest"], r["checked_at"]
        if r["n"] and not r["has_sec"]:
            continue                                        # quarters from Yahoo only: a foreign filer, not ours
        age = (today - date.fromisoformat(latest[:10])).days if latest else None
        if age is not None and age < DUE_DAYS:
            continue                                        # its next quarter is not out yet
        wait = RECHECK_DORMANT if (age is None or age > DORMANT_DAYS) else (RECHECK_TRACKED if sym in tracked else RECHECK)
        if checked and (today - date.fromisoformat(checked[:10])).days < wait:
            continue
        out.append((0 if sym in tracked else 1, checked or "", sym))
    return [s for _, _, s in sorted(out)]


def add_new_quarters(conn, source: SecEdgarSource, sym: str, facts: dict) -> list[str]:
    """Store the quarters in `facts` that are newer than the latest one held for `sym`. Returns their period-end dates."""
    latest = conn.execute("SELECT MAX(period_end_date) FROM quarterly_data WHERE symbol = ? AND source != 'mock'", (sym,)).fetchone()[0]
    mem = _scratch(conn)
    try:
        source._process_symbol(mem, sym, facts)
        cols = [r[1] for r in mem.execute("PRAGMA table_info(quarterly_data)") if r[1] != "id"]
        new = mem.execute(f"SELECT {', '.join(cols)} FROM quarterly_data WHERE symbol = ? AND period_end_date > ? ORDER BY period_end_date",
                          (sym, latest or "")).fetchall()
    finally:
        mem.close()
    if not new:
        return []
    conn.executemany(f"INSERT OR IGNORE INTO quarterly_data ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [tuple(r) for r in new])
    conn.execute("DELETE FROM quarterly_data WHERE symbol = ? AND source = 'mock'", (sym,))
    return [r["period_end_date"] for r in new]


class UsResultsSource(DataSource):
    name = "us_results"

    def ingest_quarterly(self, conn, limit=None, symbol=None, progress=None) -> int:
        raise NotImplementedError("us_results runs as a daily job only.")

    def ingest_prices(self, conn, limit: Optional[int] = None, symbol: Optional[str] = None, progress: Optional[Callable[[int], None]] = None) -> int:
        from app.db import get_users_conn

        conn.execute("PRAGMA busy_timeout = 900000")  # a long run beside other writers (a metrics rebuild holds the file for minutes on a small server)
        sec = SecEdgarSource()
        headers = sec._headers()  # raises NotConfiguredError when SEC_EDGAR_USER_AGENT is not set
        try:
            with get_users_conn() as u:
                tracked = {r[0] for r in u.execute("SELECT DISTINCT symbol FROM tracked_positions WHERE status = 'active'")}
        except Exception:  # noqa: BLE001 - no users file (a script run): nobody is first
            tracked = set()
        symbols = [symbol] if symbol else candidates(conn, tracked)
        if limit:
            symbols = symbols[:limit]
        if not symbols:
            return 0
        ciks = {row["ticker"].upper(): int(row["cik_str"]) for row in sec._all_tickers()}
        started, updated, fails = time.time(), [], 0
        for sym in symbols:
            if time.time() - started > MAX_SECONDS:
                break
            cik = CIK_OVERRIDES.get(sym.split(":")[1]) or ciks.get(sym.split(":")[1])
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            got = []
            if cik is not None:
                time.sleep(RATE_LIMIT_SECONDS)
                try:
                    resp = requests.get(FACTS_URL.format(cik=cik), headers=headers, timeout=30)
                    if resp.status_code != 404:       # 404: no XBRL facts for this entity (a fund or trust)
                        resp.raise_for_status()
                        got = add_new_quarters(conn, sec, sym, resp.json())
                    fails = 0
                except requests.RequestException:
                    fails += 1
                    if fails >= 20:                   # SEC is blocking or down: stop, and leave these unchecked for the next run
                        print(f"us_results: stopped after 20 failed requests in a row ({len(updated)} stocks updated)")
                        break
                    continue
                except Exception as e:  # noqa: BLE001 - one company's odd filing must not stop the run
                    conn.rollback()
                    print(f"us_results: {sym}: {type(e).__name__}: {str(e)[:100]}")
            conn.execute("INSERT INTO us_results_checks (symbol, checked_at, found_at) VALUES (?, ?, ?) "
                         "ON CONFLICT(symbol) DO UPDATE SET checked_at = excluded.checked_at, found_at = COALESCE(excluded.found_at, found_at)",
                         (sym, now, now if got else None))
            conn.commit()
            if got:
                updated.append(sym)
                if progress:
                    progress(len(updated))
        if updated:  # the Analytics screens and the stock page read stock_metrics
            try:
                from app import discovery
                if len(updated) > 40:
                    discovery.build_metrics()
                else:
                    for sym in updated:
                        discovery.build_metrics(only=sym)
            except Exception as e:  # noqa: BLE001 - the daily metrics rebuild will catch up
                print(f"us_results: metrics rebuild: {type(e).__name__}")
        return len(updated)
