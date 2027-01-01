"""The outside numbers that move foreign money in and out of Indian shares: US 5- and 10-year Treasury yields and crude oil (asked for on 28 Dec 2026),
shown on the tracker beside India VIX. Daily closes from Yahoo Finance, kept in world_day; one year is fetched at each pull so a missed day fills itself.

A day still trading when the pull runs (19:30 IST is before the US close) is left out: only finished days are stored.
"""
from __future__ import annotations

from datetime import datetime, timezone

# key, Yahoo ticker, label, unit. Yahoo quotes ^FVX and ^TNX as the yield in percent.
SERIES = [
    ("us5y", "^FVX", "US 5-year yield", "%"),
    ("us10y", "^TNX", "US 10-year yield", "%"),
    ("brent", "BZ=F", "Brent crude", "$"),
    ("wti", "CL=F", "WTI crude", "$"),
]
VIX_INDEX = "India VIX"


def fetch(conn) -> tuple[int, list[str]]:
    """Store a year of finished daily closes for each series. Returns (rows written, problems)."""
    import yfinance as yf

    today = datetime.now(timezone.utc).date().isoformat()
    n, problems = 0, []
    for key, ticker, label, _ in SERIES:
        try:
            h = yf.Ticker(ticker).history(period="1y", interval="1d", auto_adjust=False)
            rows = [(key, ts.date().isoformat(), float(c)) for ts, c in h["Close"].dropna().items() if ts.date().isoformat() < today]
            if not rows:
                problems.append(f"{label}: no data")
                continue
            conn.executemany("INSERT INTO world_day (name, date, close) VALUES (?,?,?) ON CONFLICT(name, date) DO UPDATE SET close = excluded.close", rows)
            n += len(rows)
        except Exception as e:  # noqa: BLE001 - Yahoo fails in assorted ways; the tracker's own data does not depend on it
            problems.append(f"{label}: {e}")
    if n:
        conn.execute("INSERT INTO meta (key, value) VALUES ('world_fetched_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (datetime.now(timezone.utc).isoformat(),))
    conn.commit()
    return n, problems


REFRESH_AFTER_S = 3 * 3600
_refreshing = False


def refresh_in_background(conn) -> bool:
    """The evening pull runs before the US close, so by the next morning its yields and oil are a session old. When the page is opened and the last
    fetch is over three hours old, fetch again in a thread (the page shows the new closes on its next load). Only where the series are already stored,
    so a fresh or test database never reaches for the network. Returns whether a refresh was started."""
    global _refreshing
    if _refreshing or conn.execute("SELECT 1 FROM world_day LIMIT 1").fetchone() is None:
        return False
    row = conn.execute("SELECT value FROM meta WHERE key = 'world_fetched_at'").fetchone()
    if row:
        try:
            if (datetime.now(timezone.utc) - datetime.fromisoformat(row[0])).total_seconds() < REFRESH_AFTER_S:
                return False
        except ValueError:
            pass
    import threading

    def work():
        global _refreshing
        try:
            from app.futures import store
            with store.connect() as c:
                fetch(c)
        except Exception:  # noqa: BLE001 - the next page load tries again
            pass
        finally:
            _refreshing = False

    _refreshing = True
    threading.Thread(target=work, daemon=True, name="futures-world-refresh").start()
    return True


def _reading(rows: list[tuple[str, float]]) -> dict | None:
    """Latest close, its change on the day and over 10 sessions, and where it sits in the stored year. `rows` are (date, close), oldest first."""
    if not rows:
        return None
    d, v = rows[-1]
    closes = [c for _, c in rows]
    out = dict(date=d, value=v, chg1=v - closes[-2] if len(closes) >= 2 else None, chg10=v - closes[-11] if len(closes) >= 11 else None,
               pct10=(v / closes[-11] - 1) * 100 if len(closes) >= 11 and closes[-11] else None, lo=min(closes), hi=max(closes), n=len(closes))
    out["rank"] = round(100 * sum(1 for c in closes if c <= v) / len(closes)) if len(closes) >= 60 else None
    return out


def cards(conn, last: str) -> dict:
    """What the three tiles show. A series with nothing stored is simply missing."""
    out: dict = {}
    for key, _, label, unit in SERIES:
        rows = [(r["date"], r["close"]) for r in conn.execute("SELECT date, close FROM world_day WHERE name = ? ORDER BY date", (key,))][-260:]
        r = _reading(rows)
        if r:
            out[key] = dict(r, label=label, unit=unit)
    # the long market history has years of VIX closes; the stored sessions alone (about three months) are the fallback
    try:
        vix = [(r["date"], r["vix"]) for r in conn.execute("SELECT date, vix FROM mkt_hist WHERE date <= ? AND vix IS NOT NULL ORDER BY date", (last,))][-260:]
    except Exception:  # noqa: BLE001 - no history table yet
        vix = []
    if not vix or vix[-1][0] != last:
        vix = [(r["date"], r["close"]) for r in conn.execute("SELECT date, close FROM index_day WHERE name = ? AND date <= ? AND close IS NOT NULL ORDER BY date", (VIX_INDEX, last))]
    r = _reading(vix)
    if r:
        out["vix"] = r
    return out
