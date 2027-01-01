"""After a company's results date, pull its new quarter from IndianAPI, and only that quarter.

IndianAPI is the one source for new quarters (user decision 2026-10-18: no mixing of sources inside a quarter; BSE is no longer called here).
It usually has a company's quarter some days after the filing, so each stock is checked on a spaced schedule (CHECK_AFTER_DAYS) instead of daily,
the biggest companies first, which also spends far fewer of the monthly calls. Candidates are results_calendar rows still 'upcoming' whose date
is within LOOKBACK_DAYS. Per stock: one /historical_stats call, then the loader and the apply scripts restricted to that stock AND that one
quarter (--period): the quarter's P&L, its shareholding and, for a March quarter, that fiscal year's annual row. Nothing older is touched.
The row becomes 'refreshed' once the quarter is stored with source indianapi; until then the stock page says the results are filed and the data
is awaited. A quarter whose net profit disagrees with the filing already stored (another basis) is left as filed and noted.
The stock's analytics metrics (stock_metrics) are rebuilt after each new quarter so screens and the stock page show it.

Catch-up pass (added 2027-01-01): the calendar is filled from NSE only (BSE refuses our requests), so a BSE-only company never gets a result
date and was never refreshed. Once the filing deadline for a quarter has passed (45 days after the quarter ends, 60 for March), every Indian
stock that still lacks that quarter and is not waiting on a calendar date is pulled the same way: same source, same one-quarter rule. It is
tried CATCHUP_AFTER_DAYS after the deadline (results_catchup keeps the tries), largest companies first, at most CATCHUP_PER_RUN a day."""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from app.db import DATA_DIR
from app.ingestion.base import DataSource

LOOKBACK_DAYS = 25
CHECK_AFTER_DAYS = [6, 9, 13, 18, 24]  # the n-th check happens this many days after the results date or later
MAX_TRIES = len(CHECK_AFTER_DAYS)
MONTHLY_CAP = int(os.environ.get("INDIANAPI_MONTHLY_CAP", "1000000000"))  # no self-imposed cap (removed 2026-11-25); set INDIANAPI_MONTHLY_CAP to limit again. IndianAPI's own limits (429/402) still stop a run.
CATCHUP_AFTER_DAYS = [3, 10, 24]  # the n-th catch-up try happens this many days after the filing deadline or later
CATCHUP_GAP_DAYS = 6  # and at least this long after the previous try (a late start must not spend all tries in one week)
CATCHUP_PER_RUN = int(os.environ.get("RESULTS_CATCHUP_PER_RUN", "400"))  # IndianAPI calls a day spent on the catch-up pass
CATCHUP_MAX_AGE_DAYS = 400  # a stock whose latest quarter is older than this has stopped reporting: not chased
CATCHUP_SQL = """CREATE TABLE IF NOT EXISTS results_catchup (symbol TEXT NOT NULL, qend TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0,
    last_try TEXT, status TEXT NOT NULL DEFAULT 'pending', note TEXT, PRIMARY KEY (symbol, qend))"""   # pending | refreshed | gave_up | not_covered
IA_HOST = "https://stock.indianapi.in"
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def expected_quarter_end(event_date: str) -> str:
    """The quarter that ended before the result date (a board meeting on 10 Oct reports the quarter ended 30 Sep)."""
    d = date.fromisoformat(event_date)
    ends = [date(y, m, day) for y in (d.year, d.year - 1) for m, day in ((3, 31), (6, 30), (9, 30), (12, 31))]
    return max(q for q in ends if q < d).isoformat()


def due_quarter(today: date) -> tuple[str, date] | None:
    """The newest quarter whose filing deadline has passed, and that deadline (45 days after the quarter ends, 60 for a March quarter)."""
    ends = [date(y, m, day) for y in (today.year, today.year - 1) for m, day in ((3, 31), (6, 30), (9, 30), (12, 31))]
    due = [(q, q + timedelta(days=60 if q.month == 3 else 45)) for q in ends]
    due = [(q, dl) for q, dl in due if dl <= today]
    return (max(due)[0].isoformat(), max(due)[1]) if due else None


def catchup_candidates(conn, today: date) -> list[tuple[str, str, int]]:
    """(symbol, quarter end, tries so far) for Indian stocks that lack the due quarter and have no calendar date still being worked on."""
    dq = due_quarter(today)
    if not dq:
        return []
    qend, deadline = dq
    conn.execute(CATCHUP_SQL)
    rows = conn.execute(
        """SELECT s.symbol, COALESCE(k.tries, 0) tries, k.last_try FROM stocks s
           JOIN (SELECT symbol, MAX(period_end_date) latest FROM quarterly_data WHERE source != 'mock' GROUP BY symbol) q ON q.symbol = s.symbol
           LEFT JOIN stock_metrics m ON m.symbol = s.symbol
           LEFT JOIN results_catchup k ON k.symbol = s.symbol AND k.qend = ?
           WHERE s.market = 'IN' AND q.latest < ? AND q.latest >= ? AND COALESCE(k.status, 'pending') = 'pending' AND COALESCE(k.tries, 0) < ?
             AND NOT EXISTS (SELECT 1 FROM results_calendar c WHERE c.symbol = s.symbol AND c.status = 'upcoming' AND c.tries < ?
                             AND c.event_date > ? AND c.event_date >= ?)
           ORDER BY COALESCE(m.mcap, 0) DESC""",
        (qend, qend, (today - timedelta(days=CATCHUP_MAX_AGE_DAYS)).isoformat(), len(CATCHUP_AFTER_DAYS), MAX_TRIES,
         qend, (today - timedelta(days=LOOKBACK_DAYS)).isoformat())).fetchall()
    waited = (today - deadline).days
    rested = lambda lt: not lt or (today - date.fromisoformat(lt[:10])).days >= CATCHUP_GAP_DAYS
    return [(r["symbol"], qend, r["tries"]) for r in rows if waited >= CATCHUP_AFTER_DAYS[r["tries"]] and rested(r["last_try"])]


def _fetcher():
    spec = importlib.util.spec_from_file_location("ia_fetcher", SCRIPTS / "indianapi_backfill.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.BASE = IA_HOST  # the dev host is unreliable
    return mod


def _usage_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _used(conn) -> int:
    row = conn.execute("SELECT calls FROM ia_usage WHERE month = ?", (_usage_month(),)).fetchone()
    return row[0] if row else 0


def _bump(conn, n=1) -> None:
    conn.execute("INSERT INTO ia_usage (month, calls) VALUES (?, ?) ON CONFLICT(month) DO UPDATE SET calls = calls + ?", (_usage_month(), n, n))
    conn.commit()


def _ia_eligible(conn, sym: str) -> bool:
    ticker = sym.split(":")[-1]
    if "&" in ticker or "-" in ticker:  # these tickers resolve unreliably at IndianAPI
        return False
    bad = conn.execute("SELECT 1 FROM ia_basis_status WHERE symbol = ? AND status = 'reverted'", (sym,)).fetchone() if _has(conn, "ia_basis_status") else None
    if bad:
        return False
    try:
        from app.indianapi_db import get_indianapi_conn
        c = get_indianapi_conn()
        try:
            row = c.execute("SELECT status FROM ia_stock WHERE symbol = ?", (sym,)).fetchone()
        finally:
            c.close()
    except Exception:  # noqa: BLE001 - no staging file means no coverage knowledge: let the fetch decide
        return True
    return row is None or row[0] != "held_out"


def _has(conn, table: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _run_scripts(sym: str, qend: str) -> None:
    """Load the stock into the staging DB, then apply only the quarter that just reported (and its fiscal year when it is a March quarter).
    The basis gate is not re-run: it judges a stock's whole history and can delete it, which a one-quarter refresh must never do."""
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS.parent)}
    steps = [("load_indianapi.py", []), ("apply_indianapi_quarterly.py", ["--apply", "--period", qend]), ("apply_indianapi_holdings.py", ["--apply", "--period", qend])]
    if qend.endswith("-03-31"):
        steps.append(("apply_indianapi_annual.py", ["--period", qend]))
    for script, extra in steps:
        r = subprocess.run([sys.executable, str(SCRIPTS / script), "--symbols", sym, *extra], cwd=str(SCRIPTS.parent), env=env, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError(f"{script}: {(r.stderr or r.stdout)[-200:]}")


def _quarter_source(conn, sym: str, qend: str) -> str | None:
    """Source of the stored row for that quarter, or None when it is not there yet."""
    row = conn.execute("SELECT source FROM quarterly_data WHERE symbol = ? AND period_end_date = ? AND (revenue_cr IS NOT NULL OR net_profit_cr IS NOT NULL)", (sym, qend)).fetchone()
    return row[0] if row else None


def _from_nse_filing(conn, sym: str, qend: str) -> bool:
    """For a stock IndianAPI does not cover (tickers with & or -, or a failed identity check): the quarter from the company's own filing at NSE
    (nse_integrated_source.py). It only adds quarters the stock does not have, never touching a stored row. True when `qend` is now stored."""
    if _quarter_source(conn, sym, qend):
        return True
    try:
        from app.ingestion.nse_integrated_source import NseIntegratedSource
        NseIntegratedSource().ingest_quarterly(conn, symbol=sym)
    except Exception:  # noqa: BLE001 - not listed at NSE, or NSE unreachable: stays not covered
        conn.rollback()
    return _quarter_source(conn, sym, qend) is not None


class ResultsRefreshSource(DataSource):
    name = "results_refresh"

    def ingest_quarterly(self, conn, limit=None, symbol=None, progress=None) -> int:
        raise NotImplementedError("results_refresh runs as a daily job only.")

    def ingest_prices(self, conn, limit: Optional[int] = None, symbol: Optional[str] = None, progress: Optional[Callable[[int], None]] = None) -> int:
        today = date.today()
        conn.execute("PRAGMA busy_timeout = 900000")  # beside other writers (the US job, a metrics rebuild) on a small server
        rows = conn.execute(
            """SELECT c.symbol, c.event_date, c.tries FROM results_calendar c LEFT JOIN stock_metrics s ON s.symbol = c.symbol
               WHERE c.status = 'upcoming' AND c.event_date <= ? AND c.event_date >= ? AND c.tries < ? ORDER BY COALESCE(s.mcap, 0) DESC""",
            (today.isoformat(), (today - timedelta(days=LOOKBACK_DAYS)).isoformat(), MAX_TRIES)).fetchall()
        # spaced checks: the n-th check waits CHECK_AFTER_DAYS[n] days from the results date (IndianAPI lags the filing)
        rows = [r for r in rows if (today - date.fromisoformat(r["event_date"])).days >= CHECK_AFTER_DAYS[r["tries"]]]
        if symbol:
            rows = [r for r in rows if r["symbol"] == symbol]
        if limit:
            rows = rows[:limit]
        key = os.environ.get("INDIANAPI_KEY", "").strip()
        if not key:
            print("results_refresh: IndianAPI key not set, nothing to refresh")
            return 0
        fetcher = _fetcher()
        client = fetcher.Client(key, 10 ** 9)  # our own monthly cap (ia_usage) governs; the client adds pacing and the outage breaker
        done, notes, ia_stopped, net_fails = 0, [], None, 0
        for r in rows:
            sym, ev = r["symbol"], r["event_date"]
            qend, note = expected_quarter_end(ev), []
            if not _ia_eligible(conn, sym):
                conn.execute("UPDATE results_calendar SET status = 'not_covered', last_try = ?, note = ? WHERE symbol = ? AND event_date = ?",
                             (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "not covered by IndianAPI", sym, ev))
                conn.commit()
                continue
            if ia_stopped:
                break                                           # budget or outage: leave the rest for the next run, tries untouched
            if _used(conn) >= MONTHLY_CAP:
                ia_stopped = f"IndianAPI monthly cap {MONTHLY_CAP} reached"
                break
            try:
                p = fetcher._path("historical_stats", sym.split(":")[-1])
                if p.exists() and datetime.now().timestamp() - p.stat().st_mtime < 20 * 3600:
                    body, err = json.loads(p.read_text()), None  # fetched earlier today (a failed apply is retried without a new call)
                else:
                    body, err = client.get("historical_stats", {"stock_name": sym.split(":")[-1], "stats": "all"})
                    if err and err.startswith("net:"):   # the request never reached IndianAPI: no call spent, no check used up, try again next run
                        net_fails += 1
                        if net_fails >= 5:
                            ia_stopped = "IndianAPI unreachable (5 network errors in a row)"
                            break
                        continue
                    net_fails = 0
                    _bump(conn)
                    if isinstance(body, dict) and "error" not in body and body:
                        p.write_text(json.dumps(body))
                if isinstance(body, dict) and "error" not in body and body:
                    _run_scripts(sym, qend)
                else:
                    note.append(f"indianapi: {err or 'no data'}")
            except Exception as e:  # noqa: BLE001 - budget (401/402/403/429, breaker) stops IndianAPI for this run
                ia_stopped = f"IndianAPI stopped: {str(e)[:80]}"
                break
            got = _quarter_source(conn, sym, qend) == "indianapi"
            if not got:
                note.append("results filed; quarter not yet at IndianAPI")
            conn.execute("UPDATE results_calendar SET status = ?, tries = tries + 1, last_try = ?, note = ? WHERE symbol = ? AND event_date = ?",
                         ("refreshed" if got else "upcoming", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "; ".join(note) or None, sym, ev))
            conn.commit()
            if got:
                done += 1
                try:
                    from app import discovery
                    discovery.build_metrics(only=sym)
                except Exception as e:  # noqa: BLE001
                    notes.append(f"{sym} metrics: {type(e).__name__}")
            if progress:
                progress(done)
        if not ia_stopped and not symbol:
            n, why = self._catch_up(conn, fetcher, client, today, limit, progress, done)
            done += n
            if why:
                notes.append(why)
        if ia_stopped:
            notes.append(ia_stopped)
        if notes:
            print("results_refresh:", "; ".join(notes))
        return done

    def _catch_up(self, conn, fetcher, client, today: date, limit, progress, done_before: int = 0) -> tuple[int, str | None]:
        """The catch-up pass (module docstring). Returns (quarters stored, why it stopped early or None)."""
        stamp = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        save = lambda sym, qend, status, note, bump: (conn.execute(
            "INSERT INTO results_catchup (symbol, qend, tries, last_try, status, note) VALUES (?,?,?,?,?,?) ON CONFLICT(symbol, qend) DO UPDATE SET "
            "tries = tries + ?, last_try = excluded.last_try, status = excluded.status, note = excluded.note", (sym, qend, bump, stamp(), status, note, bump)), conn.commit())
        done, calls, net_fails, built = 0, 0, 0, []
        for sym, qend, tries in catchup_candidates(conn, today)[: limit or None]:
            if calls >= CATCHUP_PER_RUN:
                break
            if _used(conn) >= MONTHLY_CAP:
                return done, f"IndianAPI monthly cap {MONTHLY_CAP} reached"
            if not _ia_eligible(conn, sym):
                got = _from_nse_filing(conn, sym, qend)
                last_try = tries + 1 >= len(CATCHUP_AFTER_DAYS)
                save(sym, qend, "refreshed" if got else ("not_covered" if last_try else "pending"),
                     "from the NSE filing (not covered by IndianAPI)" if got else "not covered by IndianAPI; no NSE filing read", 1)
                if got:
                    done += 1
                    built.append(sym)
                continue
            note = None
            try:
                p = fetcher._path("historical_stats", sym.split(":")[-1])
                if p.exists() and datetime.now().timestamp() - p.stat().st_mtime < 20 * 3600:
                    body, err = json.loads(p.read_text()), None
                else:
                    body, err = client.get("historical_stats", {"stock_name": sym.split(":")[-1], "stats": "all"})
                    if err and err.startswith("net:"):   # never reached IndianAPI: no call spent, no try used
                        net_fails += 1
                        if net_fails >= 5:
                            return done, "IndianAPI unreachable (5 network errors in a row)"
                        continue
                    net_fails = 0
                    calls += 1
                    _bump(conn)
                    if isinstance(body, dict) and "error" not in body and body:
                        p.write_text(json.dumps(body))
                if isinstance(body, dict) and "error" not in body and body:
                    try:
                        _run_scripts(sym, qend)
                    except Exception as e:  # noqa: BLE001 - one stock's load or apply failing must not stop the pass
                        note = f"apply failed: {str(e)[:120]}"
                else:
                    note = f"indianapi: {err or 'no data'}"
            except Exception as e:  # noqa: BLE001 - budget (401/402/403/429, breaker) stops IndianAPI for this run
                return done, f"IndianAPI stopped: {str(e)[:80]}"
            got = _quarter_source(conn, sym, qend) == "indianapi"
            last_try = tries + 1 >= len(CATCHUP_AFTER_DAYS)
            save(sym, qend, "refreshed" if got else ("gave_up" if last_try else "pending"), None if got else (note or "quarter not at IndianAPI"), 1)
            if got:
                done += 1
                built.append(sym)
                if progress:
                    progress(done_before + done)
        try:  # the Analytics screens and the stock page read stock_metrics
            from app import discovery
            if len(built) > 40:
                discovery.build_metrics()
            else:
                for sym in built:
                    discovery.build_metrics(only=sym)
        except Exception as e:  # noqa: BLE001 - the daily metrics rebuild will catch up
            return done, f"metrics rebuild: {type(e).__name__}"
        return done, None
