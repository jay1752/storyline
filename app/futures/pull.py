"""The futures tracker's daily pull: fetch the NSE files that are missing, store each trading day, and work out what the day adds up to.

    run()            everything a scheduled or manual pull does; safe to run any number of times (a stored day is never fetched again)
    ingest_day()     one day's files -> rows (no network; also what the tests call)
    rebuild_derived  fut_agg (all-month OI, fresh OI, day type per stock) and the F&O breadth for the stored days
    history.sync     hist_day and mkt_hist (the long history the own-percentile readings use) from the stored days, after each pull

A day counts once NSE has published its F&O bhavcopy (about 7 pm IST), and is stored only when its cash file and index file are there too. The
pull is cumulative: nothing is overwritten except the same day's rows when it is fetched again. Optional parts (FII/DII flows, filings, deals,
the ban list, position limits) fail softly: the pull records a warning and goes on, since a missing extra must not cost the day's core rows.
"""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.futures import history, nse, store

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_SESSIONS = 35         # trading days kept up to date: the 30 the pages chart, plus a few spare
MIN_LOOKBACK = 90             # calendar days searched at least; a longer backfill searches about 1.6 calendar days per session asked for
DEALS_DAYS = 120              # how far back a stock's bulk and block deals are read when it is first tracked


def today_ist() -> date:
    return datetime.now(IST).date()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------------------------------------------------------------ one day
def ingest_day(conn, raw: Path, d: date) -> int:
    """Store day d from the raw files in `raw`. Returns the rows written, or 0 when the day's core files are not all there.

    Cash rows are kept for every EQ-series stock, not only today's F&O stocks: a stock that joined F&O last week still has the cash history its
    two-week baseline needs, and one that left keeps its record."""
    fo_p, cash_p, idx_p = raw / nse.f_fo(d), raw / nse.f_cash(d), raw / nse.f_index(d)
    if not (fo_p.exists() and cash_p.exists() and idx_p.exists()):
        return 0
    fo = nse.read_fo(fo_p)
    if not fo:
        return 0
    symbols = {r["symbol"] for r in fo}
    cash = nse.read_cash(cash_p)
    idx = nse.read_indices(idx_p)
    day = d.isoformat()
    fo = [r for r in fo if r["date"] == day]
    cash = [r for r in cash if r["date"] == day]
    if not fo or not cash:
        return 0

    conn.execute("DELETE FROM fut_day WHERE date = ?", (day,))
    conn.executemany(
        "INSERT INTO fut_day (symbol, date, expiry, lot, open, high, low, close, settle, prev_close, underlying, oi, d_oi, volume, value, trades) "
        "VALUES (:symbol,:date,:expiry,:lot,:open,:high,:low,:close,:settle,:prev_close,:underlying,:oi,:d_oi,:volume,:value,:trades)", fo)
    conn.executemany(
        "INSERT OR REPLACE INTO cash_day (symbol, date, prev_close, open, high, low, close, vwap, volume, delivered, delivery_pct, trades, turnover_lacs) "
        "VALUES (:symbol,:date,:prev_close,:open,:high,:low,:close,:vwap,:volume,:delivered,:delivery_pct,:trades,:turnover_lacs)", cash)
    conn.executemany(
        "INSERT OR REPLACE INTO index_day (name, date, open, high, low, close, change_pct, pe, pb, div_yield) "
        "VALUES (:name,:date,:open,:high,:low,:close,:change_pct,:pe,:pb,:div_yield)", [r for r in idx if r["date"] == day])
    n = len(fo) + len(cash) + len(idx)

    part_p = raw / nse.f_participants(d)
    if part_p.exists():
        n += _store_participants(conn, day, nse.read_participants(part_p))
    mw_p = raw / nse.f_mwpl(d)
    if mw_p.exists():
        try:
            mw = [r for r in nse.read_mwpl(mw_p) if r["symbol"] in symbols]
            conn.executemany("INSERT OR REPLACE INTO mwpl_day (symbol, date, mwpl, oi, fut_equiv_oi, limit_next) VALUES (:symbol,:date,:mwpl,:oi,:fut_equiv_oi,:limit_next)",
                             [r for r in mw if r["date"] == day])
            n += len(mw)
        except (OSError, ValueError, KeyError) as e:
            logger.info("futures: mwpl file for %s unreadable: %s", day, e)
    ban_p = raw / nse.f_ban(d)
    if ban_p.exists():
        _store_ban(conn, ban_p)
    conn.execute("INSERT OR REPLACE INTO session (date, pulled_at, n_stocks) VALUES (?,?,?)", (day, _now(), len(symbols)))
    conn.commit()
    return n


def _store_participants(conn, day: str, p: dict) -> int:
    if not p:
        return 0
    fii, cl = p.get("FII", {}), p.get("Client", {})
    row = dict(date=day, fii_idx_long=fii.get("Future Index Long"), fii_idx_short=fii.get("Future Index Short"),
               fii_stk_long=fii.get("Future Stock Long"), fii_stk_short=fii.get("Future Stock Short"),
               fii_call_long=fii.get("Option Index Call Long"), fii_call_short=fii.get("Option Index Call Short"),
               fii_put_long=fii.get("Option Index Put Long"), fii_put_short=fii.get("Option Index Put Short"),
               client_idx_long=cl.get("Future Index Long"), client_idx_short=cl.get("Future Index Short"), participants_json=json.dumps(p))
    conn.execute("INSERT OR IGNORE INTO market_day (date) VALUES (?)", (day,))
    conn.execute("UPDATE market_day SET fii_idx_long=:fii_idx_long, fii_idx_short=:fii_idx_short, fii_stk_long=:fii_stk_long, fii_stk_short=:fii_stk_short, "
                 "fii_call_long=:fii_call_long, fii_call_short=:fii_call_short, fii_put_long=:fii_put_long, fii_put_short=:fii_put_short, "
                 "client_idx_long=:client_idx_long, client_idx_short=:client_idx_short, participants_json=:participants_json WHERE date=:date", row)
    return 1


def _store_ban(conn, path: Path) -> None:
    day, syms = nse.read_ban(path)
    if day:
        conn.execute("DELETE FROM ban_day WHERE date = ?", (day,))
        conn.executemany("INSERT OR IGNORE INTO ban_day (date, symbol) VALUES (?,?)", [(day, s) for s in syms])


# ------------------------------------------------------------------------------------------------------------------------ what a day adds up to
def day_type(price_chg: float | None, d_oi: float | None) -> str | None:
    """LB long buildup (price up, fresh OI), SC short covering (price up, OI down), SB short buildup (price down, fresh OI), LU long unwinding."""
    if price_chg is None or d_oi is None or price_chg == 0:
        return None
    if price_chg > 0:
        return "LB" if d_oi > 0 else "SC"
    return "SB" if d_oi > 0 else "LU"


def stored_sessions(conn) -> list[str]:
    return [r["date"] for r in conn.execute("SELECT date FROM session ORDER BY date")]


def rebuild_derived(conn, dates: list[str] | None = None) -> None:
    """(Re)compute fut_agg and the market breadth for `dates` (default: every stored day). Each day is judged against the session before it, so the
    days run oldest first, and a newly stored older day is why a rebuild may be needed for the days after it."""
    sessions = stored_sessions(conn)
    prev = {d: (sessions[i - 1] if i else None) for i, d in enumerate(sessions)}
    for d in dates or sessions:
        p = prev.get(d)
        conn.execute("DELETE FROM fut_agg WHERE date = ?", (d,))
        # Price change against the previous STORED session's close. NSE's prev_close is the previous trading session's, which after a special session (the
        # Diwali Muhurat hour is not stored) is that hour's close, not the regular close the open interest change is measured from; a split, bonus or
        # demerger day (the close a fraction or multiple of the reference) gets no day type.
        ref = {r["symbol"]: r["close"] for r in conn.execute("SELECT symbol, close FROM cash_day WHERE date = ?", (p,))} if p else {}
        chg = {}
        for r in conn.execute("SELECT symbol, close, prev_close FROM cash_day WHERE date = ?", (d,)):
            a = ref.get(r["symbol"]) or r["prev_close"]
            split = bool(a and r["close"]) and (a / r["close"] >= history.BREAK_HI or a / r["close"] <= history.BREAK_LO)
            chg[r["symbol"]] = None if r["close"] is None or a is None or split else r["close"] - a
        totals = conn.execute("SELECT symbol, SUM(oi) AS oi_all, SUM(volume * COALESCE(lot, 0)) AS vol_qty FROM fut_day WHERE date = ? GROUP BY symbol", (d,)).fetchall()
        fresh, had_prev = {}, set()
        if p:
            had_prev = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM fut_day WHERE date = ?", (p,))}
            for r in conn.execute(
                    "SELECT c.symbol, SUM(c.oi - COALESCE(q.oi, 0)) AS doi FROM fut_day c LEFT JOIN fut_day q "
                    "ON q.symbol = c.symbol AND q.expiry = c.expiry AND q.date = ? WHERE c.date = ? AND c.oi > 0 GROUP BY c.symbol", (p, d)):
                fresh[r["symbol"]] = r["doi"]
        rows = []
        for t in totals:
            s = t["symbol"]
            doi = (fresh.get(s, 0) if s in had_prev else None)
            rows.append((s, d, t["oi_all"], doi, t["vol_qty"], day_type(chg.get(s), doi)))
        conn.executemany("INSERT INTO fut_agg (symbol, date, oi_all, d_oi, vol_qty, cls) VALUES (?,?,?,?,?,?)", rows)

        # market breadth: contracts open today and listed the day before, per stock, against that stock's price move
        counts = dict(LB=0, SC=0, SB=0, LU=0)
        n_fno = 0
        if p:
            doi_by = {r["symbol"]: r["doi"] for r in conn.execute(
                "SELECT c.symbol, SUM(c.oi - q.oi) AS doi FROM fut_day c JOIN fut_day q ON q.symbol = c.symbol AND q.expiry = c.expiry AND q.date = ? "
                "WHERE c.date = ? AND c.expiry > ? GROUP BY c.symbol", (p, d, d))}
            n_fno = len(doi_by)
            for s, doi in doi_by.items():
                c = chg.get(s)
                if c is None or c == 0 or not doi:
                    continue
                counts[day_type(c, doi)] += 1
        conn.execute("INSERT OR IGNORE INTO market_day (date) VALUES (?)", (d,))
        conn.execute("UPDATE market_day SET lb=?, sc=?, sb=?, lu=?, n_fno=? WHERE date=?",
                     (counts["LB"], counts["SC"], counts["SB"], counts["LU"], n_fno, d) if p else (None, None, None, None, None, d))
    conn.commit()


# ------------------------------------------------------------------------------------------------------------------------ the pull
def _candidates(today: date, holidays: set[str], lookback: int = MIN_LOOKBACK):
    d = today
    while (today - d).days <= lookback:
        if d.weekday() < 5 and d.isoformat() not in holidays:
            yield d
        d -= timedelta(days=1)


def expected_last_session(holidays: set[str], now: datetime | None = None) -> date:
    """The newest trading day whose files should be out by now: today once it is past about 7:15 pm IST, else the day before; weekends and holidays skipped."""
    now = now or datetime.now(IST)
    d = now.date()
    if now.hour * 60 + now.minute < 19 * 60 + 15:
        d -= timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in holidays:
        d -= timedelta(days=1)
    return d


def tracked_symbols(conn) -> set[str]:
    """The stocks whose filings and deals are read on each pull: every Open, Planned and Watching stock (the groups are worked out, see buckets.py)."""
    from app.futures import buckets
    return set(buckets.classify(conn))


def run(progress=None, sessions: int = DEFAULT_SESSIONS, client: nse.Client | None = None, corp: bool = True) -> int:
    """Bring the tracker up to date: new sessions, then the extras. Returns rows written. `sessions` is how many recent trading days to hold."""
    warnings: list[str] = []
    written = 0

    def tick(n: int = 0) -> None:
        nonlocal written
        written += n
        if progress:
            progress(written)

    with store.connect() as conn:
        client = client or nse.Client(store.raw_dir())
        have = set(stored_sessions(conn))

        # 1. the exchange holiday list decides which weekdays to look for; it is also kept for the calendar
        hol_json = client.api("/api/holiday-master?type=trading")
        hols = nse.read_holidays(hol_json)
        if hols:
            conn.execute("DELETE FROM calendar WHERE kind = 'Holiday'")
            conn.executemany("INSERT OR IGNORE INTO calendar (date, kind, event) VALUES (?, 'Holiday', ?)", [(h["date"], f"Exchange holiday ({h['event']})") for h in hols])
            conn.commit()
        else:
            hols = [dict(date=r["date"]) for r in conn.execute("SELECT date FROM calendar WHERE kind = 'Holiday'")]
            warnings.append("holiday list unavailable; using the stored one")
        holidays = {h["date"] for h in hols}

        # 2. find the sessions to hold: stored ones count, a missing one is fetched; a day with no F&O file yet (today before 7 pm, or a holiday) is skipped
        want, found, to_ingest = sessions + 1, [], []     # one more than shown: the oldest only serves as the "previous day" for its neighbour
        for d in _candidates(today_ist(), holidays, max(MIN_LOOKBACK, int(want * 1.6) + 10)):
            if len(found) >= want:
                break
            if d.isoformat() in have:
                found.append(d)
                continue
            if client.file(nse.f_fo, d) == "missing":
                continue
            ok = all(client.file(fn, d) != "missing" for fn in (nse.f_cash, nse.f_index))
            if not ok:
                warnings.append(f"{d}: cash or index file not out yet")
                continue
            client.file(nse.f_participants, d)           # optional extras: a miss costs nothing
            client.file(nse.f_mwpl, d)
            client.file(nse.f_ban, d)
            found.append(d)
            to_ingest.append(d)
        for d in sorted(to_ingest):
            try:
                tick(ingest_day(conn, client.raw, d))
            except Exception as e:  # noqa: BLE001 - a corrupt download: remove it so the next pull fetches it again
                conn.rollback()
                for fn in (nse.f_fo, nse.f_cash, nse.f_index):
                    try:
                        client.path(fn, d).unlink()
                    except OSError:
                        pass
                warnings.append(f"{d}: could not read its files ({e}); they will be fetched again")
                found = [x for x in found if x != d]
        # the ban list for the next trading day is published the evening before; the latest one is worth having even before its day is stored
        if found:
            nxt = max(found) + timedelta(days=1)
            while nxt.weekday() >= 5 or nxt.isoformat() in holidays:
                nxt += timedelta(days=1)
            if client.file(nse.f_ban, nxt, force=True) != "missing":
                _store_ban(conn, client.path(nse.f_ban, nxt))
                conn.commit()
        if to_ingest:
            rebuild_derived(conn)
        # NSE publishes a day's position-limit file a little after its F&O file, so a recent day stored without one is tried again
        for d in sorted(found)[-4:]:
            if not conn.execute("SELECT 1 FROM mwpl_day WHERE date = ? LIMIT 1", (d.isoformat(),)).fetchone() and client.file(nse.f_mwpl, d) != "missing":
                try:
                    syms = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM fut_day WHERE date = ?", (d.isoformat(),))}
                    mw = [r for r in nse.read_mwpl(client.path(nse.f_mwpl, d)) if r["symbol"] in syms and r["date"] == d.isoformat()]
                    conn.executemany("INSERT OR REPLACE INTO mwpl_day (symbol, date, mwpl, oi, fut_equiv_oi, limit_next) VALUES (:symbol,:date,:mwpl,:oi,:fut_equiv_oi,:limit_next)", mw)
                    conn.commit()
                except (OSError, ValueError, KeyError):
                    pass

        # 3. extras: FII/DII cash flows, board meetings, filings and actions, named deals
        try:
            tick(_refresh_flows(conn, sorted(found)))
        except Exception as e:  # noqa: BLE001 - a missing extra must not cost the day's core rows
            warnings.append(f"FII/DII flows: {e}")
        try:
            tick(_refresh_meetings(conn, client))
        except Exception as e:  # noqa: BLE001
            warnings.append(f"board meetings: {e}")
        if corp:
            try:
                tick(refresh_deals_snapshot(conn, client))
            except Exception as e:  # noqa: BLE001
                warnings.append(f"deals snapshot: {e}")
            for s in sorted(tracked_symbols(conn)):
                try:
                    tick(refresh_symbol(conn, client, s))
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"{s}: filings/deals {e}")

        try:      # which stocks are Buy plans, Potential, Watching and Open today (the price watch reads this file)
            from app.futures import buckets
            buckets.write_groups(conn)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"plan groups: {e}")

        try:      # the long history behind the own-percentile readings grows with every pull
            history.sync(conn, stored_sessions(conn)[-sessions:])
            conn.commit()
        except Exception as e:  # noqa: BLE001 - an extra: the day's core rows are already stored
            conn.rollback()
            warnings.append(f"history: {e}")

        try:      # the score as at each new session, kept so the list can say "day N at +4" (after the history sync: the score reads it)
            from app.futures import streak
            streak.record(conn)
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            warnings.append(f"score history: {e}")

        try:      # US yields and crude oil for the overview tiles; an extra, so a Yahoo failure only leaves a warning
            from app.futures import world
            n_world, problems = world.fetch(conn)
            tick(n_world)
            warnings.extend(f"world: {p}" for p in problems)
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            warnings.append(f"world: {e}")

        try:      # the sector tab's inputs: the map, index members and weights, index history, NSDL's fortnight file, the stock rows (sector_src.py)
            from app.futures import sector_calc, sector_src
            n_sec, problems = sector_src.refresh(conn, client)
            tick(n_sec)
            warnings.extend(problems)
            sector_calc.forget()
            try:      # runs, phases, triggers and back-test cards for the Sector rotation tab, recomputed on the data just stored (sector_bt.py)
                from app.futures import sector_bt
                sector_bt.refresh(conn)
            except Exception as e:  # noqa: BLE001 - soft: the tab recomputes on its next load
                warnings.append(f"sector back-tests: {e}")
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            warnings.append(f"sectors: {e}")

        latest = max(stored_sessions(conn), default="")
        store.set_meta(conn, "last_pull_at", _now())
        store.set_meta(conn, "last_pull_warnings", json.dumps(warnings[:20]))
        store.set_meta(conn, "last_session", latest)
        conn.commit()
        due = expected_last_session(holidays)
        if latest < due.isoformat():
            # The job is not done until the newest expected day is stored. Failing (rather than succeeding with nothing new) lets the scheduler try
            # again in two hours instead of treating today's job as finished.
            raise RuntimeError(f"NSE has not published {due:%a %d %b}'s files yet (stored to {latest or 'nothing'}). The next check will try again.")
    return written


def _refresh_flows(conn, found: list[date]) -> int:
    """FII and DII cash flows (rupees crore) for the stored days, from TapeTide."""
    if not found:
        return 0
    months, m = [], date(found[0].year, found[0].month, 1)
    while m <= found[-1]:
        months.append(m)
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    flows = nse.fetch_flows(months)
    stored = set(stored_sessions(conn))
    n = 0
    for day, (fii, dii) in flows.items():
        if day in stored:
            conn.execute("INSERT OR IGNORE INTO market_day (date) VALUES (?)", (day,))
            conn.execute("UPDATE market_day SET fii_cash = ?, dii_cash = ? WHERE date = ?", (fii, dii, day))
            n += 1
    conn.commit()
    return n


def _refresh_meetings(conn, client: nse.Client) -> int:
    syms = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM cash_day")}
    rows = nse.read_meetings(client.api("/api/event-calendar"), syms)
    if not rows:
        return 0
    conn.execute("DELETE FROM event WHERE kind = 'meeting'")
    conn.executemany("INSERT OR REPLACE INTO event (symbol, date, time, kind, title, text, url) VALUES (:symbol,:date,:time,:kind,:title,:text,:url)", rows)
    conn.commit()
    return len(rows)


def refresh_symbol(conn, client: nse.Client, symbol: str) -> int:
    """Filings, corporate actions and 120 days of named deals for one stock. Run for every tracked stock on each pull, and when one is added."""
    n = 0
    page = "/companies-listing/corporate-filings-actions"
    rows = nse.read_actions(client.api(f"/api/corporates-corporateActions?index=equities&symbol={symbol}", page), symbol)
    rows += nse.read_announcements(client.api(f"/api/corporate-announcements?index=equities&symbol={symbol}", page), symbol)
    if rows:
        conn.executemany("INSERT OR REPLACE INTO event (symbol, date, time, kind, title, text, url) VALUES (:symbol,:date,:time,:kind,:title,:text,:url)", rows)
        conn.commit()
        n += len(rows)
    to = today_ist()
    deals = []
    for kind in ("bulk", "block"):
        data = client.api(nse.deals_url(symbol, kind, to - timedelta(days=DEALS_DAYS), to), "/report-detail/display-bulk-and-block-deals")
        deals += nse.read_deals_history(data, symbol, kind)
    if deals:
        n += _store_deals(conn, deals)
    conn.commit()
    return n


def refresh_deals_snapshot(conn, client: nse.Client) -> int:
    syms = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM cash_day")}
    data = client.api("/api/snapshot-capital-market-largedeal", "/report-detail/display-bulk-and-block-deals")
    rows = nse.read_deals_snapshot(data, syms)
    n = _store_deals(conn, rows) if rows else 0
    conn.commit()
    return n


def _store_deals(conn, rows: list[dict]) -> int:
    """Insert deals, then redo the round-trip flag for every affected symbol-day from what is stored: one batch may hold only half of a pair."""
    for r in nse.mark_deals(rows):
        conn.execute("INSERT OR REPLACE INTO deal (date, symbol, kind, client, side, qty, price, who, round_trip) VALUES (?,?,?,?,?,?,?,?,?)",
                     (r["date"], r["symbol"], r["kind"], r["client"], r["side"], r["qty"], r["price"], r["who"], r["round_trip"]))
    for sym, day in {(r["symbol"], r["date"]) for r in rows}:
        sums: dict[str, dict[str, int]] = {}
        for d in conn.execute("SELECT client, side, qty FROM deal WHERE symbol = ? AND date = ?", (sym, day)):
            sums.setdefault(d["client"], {"BUY": 0, "SELL": 0})[d["side"].upper()] += d["qty"]
        for client, b in sums.items():
            big = max(b.values())
            conn.execute("UPDATE deal SET round_trip = ? WHERE symbol = ? AND date = ? AND client = ?",
                         (1 if big > 0 and min(b.values()) >= 0.9 * big else 0, sym, day, client))
    return len(rows)
