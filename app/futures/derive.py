"""What the pages show, worked out from the stored days: one stock's day-by-day series, its two-week summary and money-flow score, the day page,
and the list rows. Nothing here writes; every figure is recomputed from futures.db (and, for long price history, the app's price_history).

The two weeks are the last WINDOW sessions held, judged against the BASELINE sessions before them: the same split the agents read, so a number on
these pages is the number the agents had. Open interest is shown in lots of the near-month contract as it stands on the last day, so a lot-size
revision never distorts a series (NSE reports it in shares).
"""
import json
from datetime import date

from app.futures import history, indicators as ind

WINDOW, BASELINE, SHOWN = 10, 20, 30
TRACK_FROM = "2026-10-27"   # the day FII cash buying turned (user, 2026-11-21): the running totals and the "since" view count from here and only grow, never roll
MARKET_INDEX = "Nifty 50"
VIX = "India VIX"

# Thresholds of the six checks (the Smart Money Tracker's): points of starting OI, times normal, points of return, ratios.
K_FLOW, K_DELIV, K_REL, K_UP, K_DOWN, K_BACKED_DAYS, HEAVY = 5.0, 1.3, 2.0, 1.3, 0.77, 2, 1.5
SCORE_IN, SCORE_OUT = 2, -2
# Own-history rules (history.py): the flow and return checks score a stock's percentile against its own year, the delivery check needs the short and the long
# reading to agree, and a heavy day must beat the year's median day too. False scores every check by its fixed rule; `score_legacy` always has those.
CALIBRATED = True

DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
CLS_NAME = {"LB": "long buildup", "SC": "short covering", "SB": "short buildup", "LU": "long unwinding"}
_KEEP_UPPER = {"ICICI", "HDFC", "IDFC", "SBI", "LIC", "TCS", "ITC", "UPL", "NTPC", "ONGC", "BHEL", "HAL", "IRCTC", "IRFC", "PNB", "BEL", "PFC", "REC", "SAIL",
               "GAIL", "NMDC", "CDSL", "HCL", "ABB", "DLF", "BSE", "MCX", "NHPC", "SJVN", "IEX", "KPIT", "LTIMINDTREE", "LT", "JSW", "TVS", "UNO", "BLW", "AU", "IDBI", "RBL", "CG"}


# ------------------------------------------------------------------------------------------------------------------------ small helpers
def d_label(iso: str, year: bool = False) -> str:
    d = date.fromisoformat(iso)
    return f"{DOW[d.weekday()]} {d.day} {MON[d.month - 1]}" + (f" {d.year}" if year else "")


def d_short(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {MON[d.month - 1]}"


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def pct(a, b):
    return None if a is None or not b else 100.0 * (a / b - 1)


def rnd(x, n):
    return None if x is None else round(x, n)


def step(x, hi, lo):
    return 0 if x is None else 1 if x >= hi else -1 if x <= lo else 0


def pretty_name(name: str | None, symbol: str) -> str:
    """'MAX HEALTHCARE INS LTD' -> 'Max Healthcare Ins Ltd' (the app stores exchange names in capitals)."""
    if not name:
        return symbol
    return " ".join(w if w in _KEEP_UPPER else w.capitalize() for w in name.split())


# ------------------------------------------------------------------------------------------------------------------------ sessions and names
def sessions(conn, n: int | None = None, until: str | None = None) -> list[str]:
    """Stored trading days, oldest first; the last `n` when given."""
    q = "SELECT date FROM session" + (" WHERE date <= ?" if until else "") + " ORDER BY date DESC" + (f" LIMIT {int(n)}" if n else "")
    return [r["date"] for r in conn.execute(q, (until,) if until else ())][::-1]


def last_session(conn) -> str | None:
    return conn.execute("SELECT MAX(date) FROM session").fetchone()[0]


def fno_symbols(conn) -> list[str]:
    last = last_session(conn)
    return [r["symbol"] for r in conn.execute("SELECT symbol FROM fut_agg WHERE date = ? ORDER BY symbol", (last,))] if last else []


def market_names(symbols) -> dict[str, dict]:
    """Company name and the app's sector for NSE symbols, from market.db (the tracker keeps no company table of its own)."""
    symbols = list(symbols)
    out: dict[str, dict] = {}
    if not symbols:
        return out
    try:
        from app.db import get_market_conn
        with get_market_conn() as m:
            for i in range(0, len(symbols), 400):
                chunk = symbols[i:i + 400]
                for r in m.execute("SELECT symbol, name, sector FROM stocks WHERE symbol IN (%s)" % ",".join("?" * len(chunk)), [f"NSE:{s}" for s in chunk]):
                    out[r["symbol"][4:]] = {"name": r["name"], "sector": r["sector"]}
    except Exception:  # noqa: BLE001 - names are decoration; the symbol is enough
        pass
    return out


_SECTOR_INDEX = {
    "Healthcare": "Nifty Healthcare Index", "Financial Services": "Nifty Financial Services", "Information Technology": "Nifty IT",
    "Fast Moving Consumer Goods": "Nifty FMCG", "Automobile and Auto Components": "Nifty Auto", "Metals & Mining": "Nifty Metal",
    "Oil, Gas & Consumable Fuels": "Nifty Oil & Gas", "Realty": "Nifty Realty", "Power": "Nifty Energy", "Consumer Durables": "Nifty Consumer Durables",
    "Media, Entertainment & Publication": "Nifty Media", "Chemicals": "Nifty Chemicals", "Construction": "Nifty Infrastructure",
    "Capital Goods": "Nifty India Manufacturing", "Consumer Services": "Nifty India Consumption",
}


def guess_sector_index(name: str | None, sector: str | None, available: set[str]) -> str | None:
    """A starting choice of NSE sector index from the app's sector label and the company name; editable on the stock's Plan tab. Only an index
    that exists in NSE's files is returned."""
    n = (name or "").upper()
    cand = []
    if "BANK" in n:
        cand.append("Nifty Bank")
    if any(k in n for k in ("PHARMA", "LABORATOR", "LABS", "DRUG")):
        cand.append("Nifty Pharma")
    if any(k in n for k in ("HOSPITAL", "HEALTHCARE")):
        cand.append("Nifty Healthcare Index")
    if "FINANCE" in n or "CAPITAL MARKET" in n:
        cand.append("Nifty Financial Services")
    cand.append(_SECTOR_INDEX.get(sector or "", ""))
    return next((c for c in cand if c and c in available), None)


def index_names(conn) -> list[str]:
    last = last_session(conn)
    return [r["name"] for r in conn.execute("SELECT name FROM index_day WHERE date = ? ORDER BY name", (last,))] if last else []


# ------------------------------------------------------------------------------------------------------------------------ price history for indicators
def history_bars(conn, symbol: str, until: str | None = None, days: int = 800) -> list[dict]:
    """Daily bars, oldest first: the app's own price history for the long past (Yahoo, then NSE), with NSE's official bar for every day the
    tracker holds. The agents' indicators come from a mix of the same kind, so a 200-day average needs no 200 stored sessions."""
    last = until or last_session(conn)
    if not last:
        return []
    start_iso = date.fromordinal(date.fromisoformat(last).toordinal() - days).isoformat()
    bars: dict[str, dict] = {}
    try:
        from app.db import get_market_conn
        with get_market_conn() as m:
            for r in m.execute("SELECT date, open, high, low, close, volume FROM price_history WHERE symbol = ? AND date >= ? AND date <= ? AND close IS NOT NULL "
                               "ORDER BY date", (f"NSE:{symbol}", start_iso, last)):
                bars[r["date"]] = dict(date=r["date"], open=r["open"], high=r["high"], low=r["low"], close=r["close"], volume=r["volume"] or 0)
    except Exception:  # noqa: BLE001 - market.db unreadable: the tracker's own days still give short-window figures
        pass
    for r in conn.execute("SELECT date, open, high, low, close, volume FROM cash_day WHERE symbol = ? AND date >= ? AND date <= ? AND close IS NOT NULL ORDER BY date",
                          (symbol, start_iso, last)):
        bars[r["date"]] = dict(date=r["date"], open=r["open"], high=r["high"], low=r["low"], close=r["close"], volume=r["volume"] or 0)
    out = [bars[k] for k in sorted(bars)]
    for b in out:       # a bar missing a field would break a rolling formula: fall back to the close
        for k in ("open", "high", "low"):
            if b[k] is None:
                b[k] = b["close"]
    return out


def nifty_daily(conn, until: str | None = None) -> list[tuple[str, float]]:
    """Nifty 50 closes: Yahoo's long history from the app's index_prices, with NSE's own close for every day the tracker holds."""
    d: dict[str, float] = {}
    try:
        from app.db import get_market_conn
        with get_market_conn() as m:
            for r in m.execute("SELECT date, close FROM index_prices WHERE symbol = '^NSEI' AND close IS NOT NULL ORDER BY date"):
                d[r["date"]] = r["close"]
    except Exception:  # noqa: BLE001
        pass
    for r in conn.execute("SELECT date, close FROM index_day WHERE name = ? AND close IS NOT NULL ORDER BY date", (MARKET_INDEX,)):
        d[r["date"]] = r["close"]
    return [(k, d[k]) for k in sorted(d) if not until or k <= until]


_nifty_cache: dict = {}


def _nifty_map(conn) -> dict:
    """Nifty closes by date, for the own-history return readings; cached per latest stored session."""
    last = last_session(conn)
    if _nifty_cache.get("last") != last:
        _nifty_cache.clear()
        _nifty_cache["last"], _nifty_cache["map"] = last, dict(nifty_daily(conn, last))
    return _nifty_cache["map"]


# ------------------------------------------------------------------------------------------------------------------------ one stock, day by day
def lot_ref(conn, symbol: str, day: str) -> int:
    """Lot size of the nearest unexpired contract on `day`; the unit open interest is shown in."""
    r = conn.execute("SELECT lot FROM fut_day WHERE symbol = ? AND date = ? AND expiry >= ? AND lot > 0 ORDER BY expiry LIMIT 1", (symbol, day, day)).fetchone()
    return int(r["lot"]) if r else 1


def _month_labels(expiries: list[str]) -> dict[str, str]:
    """'2026-11-23' -> 'Nov'. Two expiries in the same month name (a year apart) get the year too."""
    names = [MON[date.fromisoformat(e).month - 1] for e in expiries]
    return {e: (n if names.count(n) == 1 else f"{n} {e[:4]}") for e, n in zip(expiries, names)}


def stock_series(conn, symbol: str, n: int = SHOWN, until: str | None = None, light: bool = False, sector_index: str | None = None) -> dict | None:
    """Every daily series for one stock over its last `n` sessions, aligned by date, as the Data tab and its charts need them. `light` skips the
    parts only the stock page uses (per-contract detail, indicators, filings), for the list and the scans."""
    days = sessions(conn, until=until)
    have = {r["date"] for r in conn.execute("SELECT date FROM cash_day WHERE symbol = ?", (symbol,))}
    days = [d for d in days if d in have][-n:]
    if not days:
        return None
    first, last = days[0], days[-1]
    lot = lot_ref(conn, symbol, last)

    cash = {r["date"]: r for r in conn.execute("SELECT * FROM cash_day WHERE symbol = ? AND date BETWEEN ? AND ?", (symbol, first, last))}
    agg = {r["date"]: r for r in conn.execute("SELECT * FROM fut_agg WHERE symbol = ? AND date BETWEEN ? AND ?", (symbol, first, last))}
    prev_day = conn.execute("SELECT MAX(date) FROM session WHERE date < ?", (first,)).fetchone()[0]
    prev_agg = conn.execute("SELECT oi_all FROM fut_agg WHERE symbol = ? AND date = ?", (symbol, prev_day)).fetchone() if prev_day else None

    def col(rows, key, f=lambda x: x):
        return [None if rows.get(d) is None or rows[d][key] is None else f(rows[d][key]) for d in days]

    oi_all = col(agg, "oi_all", lambda v: v / lot)
    prev_oi = [prev_agg["oi_all"] / lot if prev_agg else None] + oi_all[:-1]
    # Price change is measured from the previous stored session's close, as the day types are (pull.rebuild_derived): NSE's prev_close is the previous trading
    # session's, which after a special session (the Diwali Muhurat hour is not stored) is that hour's close. A split, bonus or demerger day has no valid change.
    closes, nse_pc = col(cash, "close"), col(cash, "prev_close")
    prev_row = conn.execute("SELECT close FROM cash_day WHERE symbol = ? AND date = ?", (symbol, prev_day)).fetchone() if prev_day else None
    pcs = [(closes[i - 1] if i else (prev_row["close"] if prev_row else None)) or nse_pc[i] for i in range(len(days))]
    brk = [bool(c_ and p_) and (p_ / c_ >= history.BREAK_HI or p_ / c_ <= history.BREAK_LO) for c_, p_ in zip(closes, pcs)]
    D: dict = dict(
        symbol=symbol, dates=days, n=len(days), lot=lot, last=last, brk=brk,
        o=col(cash, "open"), h=col(cash, "high"), l=col(cash, "low"), c=closes, pc=pcs, vwap=col(cash, "vwap"),
        vol=col(cash, "volume"), dq=col(cash, "delivered"), dp=col(cash, "delivery_pct"),
        oi_all=oi_all, oi_chg_pct=[pct(a, b) for a, b in zip(oi_all, prev_oi)], doi=col(agg, "d_oi", lambda v: v / lot), cls=[agg[d]["cls"] if d in agg else None for d in days],
        fvol=col(agg, "vol_qty", lambda v: v / lot))
    D["chg"] = [None if b else pct(c, p) for c, p, b in zip(D["c"], D["pc"], brk)]

    # market-wide and index series on the same days
    mk = {r["date"]: r for r in conn.execute("SELECT * FROM market_day WHERE date BETWEEN ? AND ?", (first, last))}
    ix: dict[str, dict] = {}
    for r in conn.execute("SELECT name, date, close, change_pct FROM index_day WHERE date BETWEEN ? AND ? AND name IN (?,?,?)", (first, last, MARKET_INDEX, VIX, sector_index or "")):
        ix.setdefault(r["name"], {})[r["date"]] = r
    D["sector_name"] = sector_index if sector_index and sector_index in ix else None
    for key, name in (("nifty", MARKET_INDEX), ("vix", VIX), ("sector", D["sector_name"])):
        rows = ix.get(name, {})
        D[key] = [rows[d]["close"] if d in rows else None for d in days]
        D[key + "_chg"] = [rows[d]["change_pct"] if d in rows else None for d in days]

    def fnum(a, b):
        return a - b if a is not None and b is not None else None
    D["fii"] = [mk[d]["fii_cash"] if d in mk else None for d in days]
    D["dii"] = [mk[d]["dii_cash"] if d in mk else None for d in days]
    D["fii_stk"] = [fnum(mk[d]["fii_stk_long"], mk[d]["fii_stk_short"]) if d in mk else None for d in days]
    D["fii_idx"] = [fnum(mk[d]["fii_idx_long"], mk[d]["fii_idx_short"]) if d in mk else None for d in days]
    D["fii_ls"] = [(mk[d]["fii_idx_long"] / mk[d]["fii_idx_short"]) if d in mk and mk[d]["fii_idx_short"] else None for d in days]
    D["br"] = {k: [mk[d][k.lower()] if d in mk else None for d in days] for k in ("LB", "SC", "SB", "LU")}
    D["n_fno"] = [mk[d]["n_fno"] if d in mk else None for d in days]

    # baseline: the BASELINE sessions before the window (whatever exists when fewer are held)
    k = len(days)
    win0 = max(0, k - WINDOW)
    base_idx = list(range(max(0, win0 - BASELINE), win0))
    D["win0"] = win0
    bdq, bvol, bdp = [D["dq"][i] for i in base_idx], [D["vol"][i] for i in base_idx], [D["dp"][i] for i in base_idx]
    bdp = [x for x in bdp if x is not None]
    D["base"] = dict(n=len(base_idx), dq=mean(bdq), vol=mean(bvol), fvol=mean([D["fvol"][i] for i in base_idx]), dp=mean(bdp), dp_min=min(bdp, default=None),
                     dp_max=max(bdp, default=None), first=days[base_idx[0]] if base_idx else None, last=days[base_idx[-1]] if base_idx else None)
    if light:
        return D

    # per-contract detail
    rows = conn.execute("SELECT * FROM fut_day WHERE symbol = ? AND date BETWEEN ? AND ? ORDER BY expiry, date", (symbol, first, last)).fetchall()
    exps = sorted({r["expiry"] for r in rows})
    labels = _month_labels(exps)
    contracts: dict[str, dict] = {}
    for e in exps:
        by = {r["date"]: r for r in rows if r["expiry"] == e}

        def cc(fn):
            return [fn(by[d]) if d in by else None for d in days]
        contracts[labels[e]] = dict(
            exp=e, close=cc(lambda r: r["close"]), basis=cc(lambda r: pct(r["close"], r["underlying"])), oi=cc(lambda r: r["oi"] / lot),
            doi=cc(lambda r: r["d_oi"] / lot if r["d_oi"] is not None else None), vol=cc(lambda r: (r["volume"] or 0) * (r["lot"] or lot) / lot),
            o=cc(lambda r: r["open"] if r["volume"] else None), h=cc(lambda r: r["high"] if r["volume"] else None), l=cc(lambda r: r["low"] if r["volume"] else None))
    D["contracts"] = contracts
    D["expiries"] = {labels[e]: e for e in exps}
    D["ctx"] = history.market_context(conn, last)
    nxt = []
    for d in days:
        live = sorted((r for r in rows if r["date"] == d and r["expiry"] >= d), key=lambda r: r["expiry"])
        tot = sum(r["oi"] or 0 for r in rows if r["date"] == d)
        nxt.append(100.0 * live[1]["oi"] / tot if len(live) > 1 and tot else None)
    D["nxt_share"] = nxt

    # indicators on the full price history, then cut to the displayed days
    bars = history_bars(conn, symbol, until=last)
    pos = {b["date"]: i for i, b in enumerate(bars)}
    allind = ind.compute_all(bars) if bars else {}
    D["ind"] = {name: [allind[name][pos[d]] if d in pos else None for d in days] for name in ind.INDICATORS} if allind else {}
    vols = [b["volume"] for b in bars]
    D["vol50"] = [mean(vols[pos[d] - 50:pos[d]]) if d in pos and pos[d] >= 1 else None for d in days]

    # filings per day and the list of what happened
    ev = conn.execute("SELECT date, time, kind, title, text, url FROM event WHERE symbol = ? AND date BETWEEN ? AND ? ORDER BY date, time", (symbol, first, last)).fetchall()
    D["ann_n"] = [sum(1 for e in ev if e["date"] == d and e["kind"] == "filing") for d in days]
    D["events"] = [dict(e) for e in ev]
    D["basis_band"] = history.basis_band(conn, symbol, D)
    return D


# ------------------------------------------------------------------------------------------------------------------------ the two weeks
def summary(D: dict, conn=None, symbol: str | None = None) -> dict:
    """The window's figures and the six money-flow checks, from a stock_series() result."""
    k, w0 = D["n"], D["win0"]
    win = list(range(w0, k))
    base = list(range(max(0, w0 - BASELINE), w0))
    S: dict = dict(enough=len(base) >= 10 and len(win) >= 10, win_first=D["dates"][w0] if win else None, win_last=D["last"], window=len(win), baseline=len(base))
    if not win or not base:
        S.update(score=None, parts={}, money=None, checks=[])
        return S
    c, pc, dq, vol, dp = D["c"], D["pc"], D["dq"], D["vol"], D["dp"]
    d0 = base[-1]
    up = [c[i] is not None and pc[i] is not None and c[i] > pc[i] for i in win]
    # Figures are rounded to what the page shows (return and flows to 0.1, ratios to 0.01) before they are scored, as the Smart Money Tracker does,
    # so a check that reads "2.0 points ahead, needs 2" is not scored 0 because the unrounded lead was 1.96.
    chg_raw, nifty_raw = pct(c[-1], c[d0]), pct(D["nifty"][-1], D["nifty"][d0])
    S["chg2w"], S["nifty2w"] = rnd(chg_raw, 1), rnd(nifty_raw, 1)
    S["sector2w"] = rnd(pct(D["sector"][-1], D["sector"][d0]), 1) if D.get("sector_name") else None
    S["rel_nifty"] = None if chg_raw is None or nifty_raw is None else rnd(chg_raw - nifty_raw, 1)
    S["up_days"] = sum(up)
    S["deliv_win"], S["deliv_base"] = mean([dp[i] for i in win]), mean([dp[i] for i in base])
    bdq = mean([dq[i] for i in base])
    S["delivqty_ratio"] = rnd(mean([dq[i] for i in win]) / bdq, 2) if bdq else None
    S["vol_ratio"] = rnd(mean([vol[i] for i in win]) / mean([vol[i] for i in base]), 2) if mean([vol[i] for i in base]) else None
    upq = [dq[i] for i, u in zip(win, up) if u and dq[i] is not None]
    brk = D.get("brk") or [False] * k
    dnq = [dq[i] for i, u in zip(win, up) if not u and not brk[i] and dq[i] is not None]
    S["deliv_up_avg"], S["deliv_down_avg"] = mean(upq), mean(dnq)
    S["deliv_updown"] = rnd(S["deliv_up_avg"] / S["deliv_down_avg"], 2) if S["deliv_up_avg"] and S["deliv_down_avg"] else None

    # futures flow: fresh longs and short covering against fresh shorts and long unwinding, as % of starting open interest
    flow, cnt = dict(LB=0.0, SB=0.0, SC=0.0, LU=0.0), dict(LB=0, SB=0, SC=0, LU=0)
    for i in win:
        cl, di = D["cls"][i], D["doi"][i]
        if cl and di is not None:
            flow[cl] += abs(di)
            cnt[cl] += 1
    # Starting open interest: the last baseline day with futures. A stock that joined F&O inside the window has none, so its own first day stands in
    # (its flow figures then measure the build from a small start; fno_since lets the page say so).
    base_with = [i for i in base if D["oi_all"][i] is not None]
    first_fut = next((i for i, v in enumerate(D["oi_all"]) if v is not None), None)
    i0 = base_with[-1] if base_with else first_fut
    oi0 = D["oi_all"][i0] if i0 is not None and D["oi_all"][i0] else None
    S["fno_since"] = None if base_with or first_fut is None else D["dates"][first_fut]
    S.update(flow=flow, flow_days=cnt, oi_start=oi0, oi_end=D["oi_all"][-1], oi_chg_pct=rnd(pct(D["oi_all"][-1], oi0), 1))
    S["bull_flow"] = None if not oi0 else rnd(100.0 * (flow["LB"] + flow["SC"]) / oi0, 1)
    S["bear_flow"] = None if not oi0 else rnd(100.0 * (flow["SB"] + flow["LU"]) / oi0, 1)
    bf = mean([D["fvol"][i] for i in base])
    wf = mean([D["fvol"][i] for i in win])      # None when the stock had no futures in the window (it left F&O, as IREDA did after 24 Nov 2026)
    S["futvol_ratio"] = rnd(wf / bf, 2) if bf and wf is not None else None

    # delivery-backed buildup: price up or down on fresh open interest and at least 1.5x the baseline's average delivered shares
    heavy = [i for i in win if dq[i] is not None and bdq and dq[i] >= HEAVY * bdq]
    S["dlb_days"] = [D["dates"][i] for i in heavy if D["cls"][i] == "LB"]
    S["dsb_days"] = [D["dates"][i] for i in heavy if D["cls"][i] == "SB"]

    # named deals in the window
    deals = _window_deals(conn, symbol or D["symbol"], D["dates"][w0], D["last"]) if conn is not None else []
    inst = [x for x in deals if x["who"] == "Institution" and not x["round_trip"]]
    S["deals_n"] = len(deals)
    S["deals_buy_cr"] = sum(x["qty"] * (x["price"] or 0) for x in inst if x["side"].upper() == "BUY") / 1e7
    S["deals_sell_cr"] = sum(x["qty"] * (x["price"] or 0) for x in inst if x["side"].upper() == "SELL") / 1e7

    net = None if S["bull_flow"] is None else S["bull_flow"] - S["bear_flow"]
    S["net_flow"] = net
    own = history.readings(conn, symbol or D["symbol"], D, S, _nifty_map(conn), full="contracts" in D) if conn is not None else {}
    nb, ns = len(S["dlb_days"]), len(S["dsb_days"])
    buy, sell = S["deals_buy_cr"], S["deals_sell_cr"]
    backed = lambda nb_, ns_: 1 if nb_ >= K_BACKED_DAYS and nb_ > ns_ else -1 if ns_ >= K_BACKED_DAYS and ns_ > nb_ else 0
    parts = dict(     # the fixed rules, on the 20-session baseline: kept as score_legacy whatever scores
        flow=step(net, K_FLOW, -K_FLOW),
        deliv=0 if S["delivqty_ratio"] is None or S["delivqty_ratio"] < K_DELIV or S["chg2w"] is None else (1 if S["chg2w"] > 0 else -1),
        rel=step(S["rel_nifty"], K_REL, -K_REL), updown=step(S["deliv_updown"], K_UP, K_DOWN), backed=backed(nb, ns),
        deals=0 if buy + sell == 0 else 1 if buy - sell >= 0.25 * (buy + sell) else -1 if sell - buy >= 0.25 * (buy + sell) else 0)
    S["parts_legacy"], S["score_legacy"] = dict(parts), sum(parts.values())
    S["dlb_days_legacy"], S["dsb_days_legacy"] = S["dlb_days"], S["dsb_days"]
    rules: dict = {}      # which checks were scored against the stock's own history ("own"); the rest keep their fixed rule ("fixed")
    if CALIBRATED and own:
        hi, lo = history.PCT_HI, history.PCT_LO
        if own.get("flow_pct") is not None and net is not None:
            parts["flow"] = 1 if own["flow_pct"] >= hi and net > 0 else -1 if own["flow_pct"] <= lo and net < 0 else 0
            rules["flow"] = "own"
        if own.get("ok_long") and S["delivqty_ratio"] is not None and S["chg2w"] is not None:
            both = S["delivqty_ratio"] >= K_DELIV and own["pct"] >= hi        # heavy against the last month AND against its own year
            parts["deliv"] = (1 if S["chg2w"] > 0 else -1) if both else 0
            rules["deliv"] = "own"
        if own.get("rel_pct") is not None and S["rel_nifty"] is not None:
            parts["rel"] = 1 if own["rel_pct"] >= hi and S["rel_nifty"] > 0 else -1 if own["rel_pct"] <= lo and S["rel_nifty"] < 0 else 0
            rules["rel"] = "own"
        if own.get("ok_long") and bdq:
            S["dlb_days"] = [D["dates"][i] for i in heavy if D["cls"][i] == "LB" and dq[i] >= HEAVY * own["med250_day"]]
            S["dsb_days"] = [D["dates"][i] for i in heavy if D["cls"][i] == "SB" and dq[i] >= HEAVY * own["med250_day"]]
            parts["backed"] = backed(len(S["dlb_days"]), len(S["dsb_days"]))
            rules["backed"] = "own"
    S["own"], S["rules"] = own, rules
    S["parts"] = parts
    S["score"] = sum(parts.values())
    S["money"] = "in" if S["score"] >= SCORE_IN else "out" if S["score"] <= SCORE_OUT else "mixed"
    S["checks"] = _explain_checks(D, S)
    return S


def score_short(D: dict, n: int = 5) -> int | None:
    """The five back-tested checks on the last n sessions against the BASELINE sessions before them (fixed rules, no named deals), each +1/0/-1.

    A second, faster reading shown beside the main score: high here and low on the 10-session score means new buying, the reverse means it is fading. The
    thresholds are the fixed ones scaled to the shorter window as in ~/fno-agents/screens/2026-12-15_window/bt_window.py (flow gap and return against Nifty by
    sqrt(n / WINDOW), backed days at least 2). It is not judged against the stock's own year, so it can differ from the main score's parts."""
    k = D["n"]
    w0 = k - n
    if w0 < 10:
        return None
    win, base = list(range(w0, k)), list(range(max(0, w0 - BASELINE), w0))
    c, pc, dq = D["c"], D["pc"], D["dq"]
    if any(c[i] is None or pc[i] is None for i in win):
        return None
    f = (n / WINDOW) ** 0.5
    d0 = base[-1]
    with_oi = [i for i in base if D["oi_all"][i]]
    oi0 = D["oi_all"][with_oi[-1]] if with_oi else None
    if not oi0:
        return None
    flow = dict(LB=0.0, SB=0.0, SC=0.0, LU=0.0)
    for i in win:
        if D["cls"][i] and D["doi"][i] is not None:
            flow[D["cls"][i]] += abs(D["doi"][i])
    net = 100.0 * (flow["LB"] + flow["SC"] - flow["SB"] - flow["LU"]) / oi0
    chg, nif = pct(c[-1], c[d0]), pct(D["nifty"][-1], D["nifty"][d0])
    bdq, wdq = mean([dq[i] for i in base]), mean([dq[i] for i in win])
    up = [c[i] > pc[i] for i in win]
    brk = D.get("brk") or [False] * k
    upq = mean([dq[i] for i, u in zip(win, up) if u])
    dnq = mean([dq[i] for i, u in zip(win, up) if not u and not brk[i]])
    heavy = [i for i in win if dq[i] is not None and bdq and dq[i] >= HEAVY * bdq]
    nb, ns = sum(1 for i in heavy if D["cls"][i] == "LB"), sum(1 for i in heavy if D["cls"][i] == "SB")
    need = max(2, round(K_BACKED_DAYS * n / WINDOW))
    return (step(net, K_FLOW * f, -K_FLOW * f)
            + (0 if not bdq or wdq is None or wdq / bdq < K_DELIV or chg is None else (1 if chg > 0 else -1 if chg < 0 else 0))
            + (0 if chg is None or nif is None else step(chg - nif, K_REL * f, -K_REL * f))
            + (step(upq / dnq, K_UP, K_DOWN) if upq and dnq else 0)
            + (1 if nb >= need and nb > ns else -1 if ns >= need and ns > nb else 0))


def _window_deals(conn, symbol: str, first: str, last: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM deal WHERE symbol = ? AND date BETWEEN ? AND ? ORDER BY date", (symbol, first, last))]


def sg(x, d=1) -> str:
    """A signed number with a real minus sign."""
    if x is None:
        return "—"
    s = f"{abs(x):,.{d}f}"
    return ("+" if x > 0 and float(s.replace(",", "")) != 0 else "−" if x < 0 and float(s.replace(",", "")) != 0 else "") + s


def fnum(x, d=2) -> str:
    return "—" if x is None else f"{x:,.{d}f}"


def _short(own: dict, key: str, what: str) -> str:
    """Why one check kept its fixed rule when the stock's history is long enough for the others: too few of its own windows for this reading, or (flow) a stock
    that joined F&O inside the window and is measured from a small first day."""
    if key == "flow_n" and own.get("flow_new"):
        return f" It joined F&O on {d_label(own['flow_new'])}, so its flow is measured from a small first day and is not ranked against its own history."
    n = own.get(key)
    return f" Only {n} of its own 10-session {what} are comparable (it needs {history.MIN_WINDOWS}), so the fixed rule applies." if own and n is not None and n < history.MIN_WINDOWS else ""


def _explain_checks(D: dict, S: dict) -> list[dict]:
    p, pl, rules, own = S["parts"], S["parts_legacy"], S["rules"], S.get("own") or {}
    hi, lo, o = history.PCT_HI, history.PCT_LO, history.ordinal
    note = f" Its own history is not long enough for this reading ({own['note']}), so the fixed rule applies." if own.get("note") and own.get("n_hist") is not None and not own.get("ok_long") else ""
    out = []

    def add(no, title, text, key=None):
        out.append(dict(no=no, title=title, score=p[key] if key else None, text=text, rule=rules.get(key, "fixed") if key in ("flow", "deliv", "rel", "backed") else "", legacy=pl[key] if key else None))

    nf = S["net_flow"]
    if nf is None:
        t = "Not enough futures history."
    else:
        t = f"Fresh longs and short covering were {S['bull_flow']:.1f}% of starting open interest, shorts and unwinding {S['bear_flow']:.1f}%: net {sg(nf, 1)} points. "
        t += (f"That is the {o(own['flow_pct'])} percentile of this stock's own 10-session flows over the past year; it needs the {hi}th or higher with a positive net, or the {lo}th or lower with a negative one."
              if rules.get("flow") == "own" else f"Needs ±{K_FLOW:g}.{note or _short(own, 'flow_n', 'flows')}")
    add(1, "Futures flow", t, "flow")
    dr = S["delivqty_ratio"]
    if dr is None:
        t = "No delivery baseline."
    else:
        way = "up" if (S["chg2w"] or 0) > 0 else "down"
        if rules.get("deliv") == "own":
            short, long_ = dr >= K_DELIV, own["pct"] >= hi
            sixty = f", {own['x60']:.2f}× its typical 10-day average of the last 60 sessions" if own.get("x60") is not None else ""
            t = (f"{dr:.2f}× the {S['baseline']}-session normal{sixty} and {own['x250']:.2f}× its typical 10-day average of the past year ({o(own['pct'])} percentile of that year), with the price {way}. "
                 f"It counts only when both are heavy: {K_DELIV:g}× the last month and the {hi}th percentile of its year."
                 + (" Heavy against the last month only: ordinary for its year, so it scores 0." if short and not long_ else " High for its year but not against the last month, so it scores 0." if long_ and not short else ""))
        else:
            t = f"{dr:.2f}× the {S['baseline']}-session normal, with the price {way}. Needs {K_DELIV:g}× or more.{note}"
    add(2, "Delivered shares vs normal", t, "deliv")
    if S["rel_nifty"] is None:
        t = "No index data."
    else:
        t = f"{sg(S['chg2w'], 1)}% against {sg(S['nifty2w'], 1)}%: {abs(S['rel_nifty']):.1f} points {'ahead' if S['rel_nifty'] >= 0 else 'behind'}. "
        t += (f"That is the {o(own['rel_pct'])} percentile of this stock's own 10-session returns against Nifty over the past year; it needs the {hi}th or higher when ahead, or the {lo}th or lower when behind."
              if rules.get("rel") == "own" else f"Needs {K_REL:g} or more either way.{note or _short(own, 'rel_n', 'returns')}")
    add(3, "Return vs Nifty", t, "rel")
    ud = S["deliv_updown"]
    add(4, "Up-day vs down-day delivery", "Needs both up and down days in the window." if ud is None else
        f"Up days delivered {ud:.2f}× as many shares as down days. Needs {K_UP:g}× or more (or {K_DOWN:g}× or less for a minus).", "updown")
    nb, ns = S["dlb_days"], S["dsb_days"]
    year = f" and {HEAVY:g}× its year's median day ({own['med250_day'] / 1e5:.1f} lakh shares)" if rules.get("backed") == "own" else ""
    add(5, "Delivery-backed buildup",
        f"{len(nb)} long day{'s' if len(nb) != 1 else ''}{' (' + ', '.join(d_short(x) for x in nb) + ')' if nb else ''} against {len(ns)} short day{'s' if len(ns) != 1 else ''}"
        f"{' (' + ', '.join(d_short(x) for x in ns) + ')' if ns else ''}. A day counts with fresh open interest and delivery at {HEAVY:g}× the baseline average{year} or more; "
        f"needs {K_BACKED_DAYS} or more, and more than the other side." + ("" if rules.get("backed") == "own" else note), "backed")
    if S["deals_n"] == 0:
        t = "None in the window, so nothing to score."
    else:
        t = (f"{S['deals_n']} deal{'s' if S['deals_n'] != 1 else ''} in the window; institutions bought ₹{S['deals_buy_cr']:,.1f} cr and sold ₹{S['deals_sell_cr']:,.1f} cr (same-day round trips left out). "
             "A net within a quarter of the total counts 0.")
    add(6, "Named bulk and block deals", t, "deals")
    return out


# ------------------------------------------------------------------------------------------------------------------------ stage, levels, gates
_trend_cache: dict[tuple, dict] = {}


def trend(conn, symbol: str) -> dict:
    """Weekly stage and the price levels the Plan tab ladders: moving averages, 52-week range, ATR. Cached per stock and latest session."""
    last = last_session(conn)
    key = (symbol, last)
    if key in _trend_cache:
        return _trend_cache[key]
    bars = history_bars(conn, symbol, until=last, days=800)
    out: dict = {}
    if len(bars) >= 20:
        close = [b["close"] for b in bars]
        a = ind.compute_all(bars)
        out.update(ema10=a["close_10_ema"][-1], dma50=a["close_50_sma"][-1] if len(bars) >= 50 else None, dma200=a["close_200_sma"][-1] if len(bars) >= 200 else None,
                   atr14=a["atr"][-1], dma20=sum(close[-20:]) / 20, hi52=max(b["high"] for b in bars[-252:]), lo52=min(b["low"] for b in bars[-252:]))
        out.update(ind.stage([(b["date"], b["close"]) for b in bars], nifty_daily(conn, last)))
    if len(_trend_cache) > 600:
        _trend_cache.clear()
    _trend_cache[key] = out
    return out


def gates(conn, symbol: str) -> dict:
    """The futures check's gates for a stock as of the latest stored day: position-limit use, ban, and the next results date."""
    last = last_session(conn)
    mw = conn.execute("SELECT mwpl, fut_equiv_oi, date FROM mwpl_day WHERE symbol = ? ORDER BY date DESC LIMIT 1", (symbol,)).fetchone()
    ban_day = conn.execute("SELECT MAX(date) FROM ban_day").fetchone()[0]
    banned = bool(ban_day and conn.execute("SELECT 1 FROM ban_day WHERE date = ? AND symbol = ?", (ban_day, symbol)).fetchone())
    res = conn.execute("SELECT MIN(date) FROM event WHERE symbol = ? AND kind = 'meeting' AND date > ? AND (title LIKE '%Result%' OR text LIKE '%financial results%')", (symbol, last or "")).fetchone()[0]
    # A stock NSE is removing from F&O gets no new month: its furthest contract stops short of the market's. Until that last expiry every holder has to close
    # out, which the flow checks read as short covering and "money in" (INOXWIND, Dec 2026), so the list and the plan say so.
    far = conn.execute("SELECT MAX(expiry) FROM fut_day WHERE date = ?", (last or "",)).fetchone()[0]
    own = conn.execute("SELECT MAX(expiry) FROM fut_day WHERE date = ? AND symbol = ?", (last or "", symbol)).fetchone()[0]
    return dict(mwpl=(100.0 * mw["fut_equiv_oi"] / mw["mwpl"]) if mw and mw["mwpl"] else None, mwpl_date=mw["date"] if mw else None,
                banned=banned, ban_day=ban_day, ban_known=bool(ban_day), next_results=res,
                last_expiry=own, leaving=bool(far and own and own < far))


def money_label(score) -> str:
    return "—" if score is None else f"{score:+d}" if score else "0"


# ------------------------------------------------------------------------------------------------------------------------ one day, every field
def raw_files(day: str) -> list[dict]:
    """The NSE files that day's rows came from, with whether each is still on disk."""
    from app.futures import nse, store
    d = date.fromisoformat(day)
    out = []
    for fn, what in ((nse.f_cash, "cash bhavcopy: price, volume, delivery"), (nse.f_fo, "F&O bhavcopy: every contract's price, open interest, volume"),
                     (nse.f_index, "index closes: Nifty 50, India VIX, sector indices"), (nse.f_participants, "participant-wise open interest: FII, DII, Pro, Client"),
                     (nse.f_mwpl, "position limits (MWPL)"), (nse.f_ban, "F&O ban list")):
        name = fn(d)
        out.append(dict(name=name, what=what, present=(store.RAW_DIR / name).exists()))
    return out


def day_view(conn, symbol: str, day: str, sector_index: str | None = None) -> dict | None:
    """Every field stored for one stock on one day, with the day around it, ready for the day page."""
    # The day's own figures (baseline, window, scores) are those as at that day, as the agents saw them; its neighbours, including the days after it,
    # come from the series up to the latest session.
    D = stock_series(conn, symbol, n=SHOWN + 10, until=day, sector_index=sector_index)
    if not D or day not in D["dates"]:
        return None
    N = stock_series(conn, symbol, n=SHOWN + 15, sector_index=sector_index)
    i = D["dates"].index(day)
    S = summary(D, conn, symbol) if i == D["n"] - 1 else summary(stock_series(conn, symbol, n=SHOWN, until=day, sector_index=sector_index, light=True), conn, symbol)
    j0 = N["dates"].index(day)
    lot = D["lot"]
    own = (S or {}).get("own") or {}
    c = lambda k: D[k][i]
    base = D["base"]
    prev_close, hi, lo = c("pc"), c("h"), c("l")
    rng = pct(hi, lo) if hi and lo else None
    in_win = i >= D["win0"]
    # baseline day range for context
    base_idx = range(max(0, D["win0"] - BASELINE), D["win0"])
    base_ranges = [100.0 * (D["h"][j] - D["l"][j]) / D["pc"][j] for j in base_idx if D["h"][j] and D["l"][j] and D["pc"][j]]
    out: dict = dict(
        symbol=symbol, day=day, label=d_label(day, True), lot=lot, i=i, in_window=in_win,
        prev=D["dates"][i - 1] if i else None, next=(N["dates"][j0 + 1] if j0 + 1 < N["n"] else None),
        cash=dict(prev_close=prev_close, open=c("o"), high=hi, low=lo, close=c("c"), vwap=c("vwap"), chg=c("chg"), volume=c("vol"), delivered=c("dq"), delivery_pct=c("dp"),
                  vol50=D["vol50"][i], vol_x50=(c("vol") / D["vol50"][i]) if D["vol50"][i] else None,
                  vol_x_base=(c("vol") / base["vol"]) if base["vol"] else None, deliv_x_base=(c("dq") / base["dq"]) if base["dq"] else None,
                  gap=pct(c("o"), prev_close), range_pct=100.0 * (hi - lo) / prev_close if hi and lo and prev_close else None,
                  base_range=mean(base_ranges), close_in_range=(100.0 * (c("c") - lo) / (hi - lo)) if hi and lo and hi != lo else None,
                  close_vs_vwap=pct(c("c"), c("vwap")), base_vol=base["vol"], base_dq=base["dq"], base_dp=base["dp"], base_dp_min=base["dp_min"], base_dp_max=base["dp_max"],
                  med250_day=own.get("med250_day"), deliv_x_med=(c("dq") / own["med250_day"]) if own.get("med250_day") and c("dq") else None),
        agg=dict(oi_all=c("oi_all"), d_oi=c("doi"), oi_chg_pct=c("oi_chg_pct"), fvol=c("fvol"), cls=c("cls"), cls_name=CLS_NAME.get(c("cls") or ""), nxt_share=D["nxt_share"][i]),
        contracts=[dict(label=k, exp=v["exp"], open=v["o"][i], high=v["h"][i], low=v["l"][i], close=v["close"][i], basis=v["basis"][i], oi=v["oi"][i], doi=v["doi"][i], vol=v["vol"][i])
                   for k, v in D["contracts"].items() if v["close"][i] is not None],
        market=dict(nifty=c("nifty"), nifty_chg=c("nifty_chg"), sector=c("sector"), sector_chg=c("sector_chg"), sector_name=D["sector_name"], vix=c("vix"), vix_chg=c("vix_chg"),
                    fii=c("fii"), dii=c("dii"), fii_stk=c("fii_stk"), fii_idx=c("fii_idx"), fii_ls=c("fii_ls"), br={k: v[i] for k, v in D["br"].items()}, n_fno=D["n_fno"][i]),
        events=[e for e in D["events"] if e["date"] == day],
        score=S.get("score") if S else None, parts=S.get("parts") if S else None,
        vs_nifty=(c("chg") - c("nifty_chg")) if c("chg") is not None and c("nifty_chg") is not None else None,
        vs_sector=(c("chg") - c("sector_chg")) if c("chg") is not None and c("sector_chg") is not None else None,
    )
    # what the day counted toward
    med = own.get("med250_day") if CALIBRATED and own.get("ok_long") else None
    heavy = bool(base["dq"] and c("dq") and c("dq") >= HEAVY * base["dq"] and (not med or c("dq") >= HEAVY * med))
    out["counts"] = dict(up=(c("c") or 0) > (c("pc") or 0), heavy=heavy, backed_long=heavy and c("cls") == "LB", backed_short=heavy and c("cls") == "SB")
    mw = conn.execute("SELECT * FROM mwpl_day WHERE symbol = ? AND date = ?", (symbol, day)).fetchone()
    out["mwpl"] = dict(pct=(100.0 * mw["fut_equiv_oi"] / mw["mwpl"]) if mw and mw["mwpl"] else None, fut_equiv_oi=mw["fut_equiv_oi"] if mw else None, mwpl=mw["mwpl"] if mw else None)
    ban_known = conn.execute("SELECT 1 FROM ban_day WHERE date = ? LIMIT 1", (day,)).fetchone()
    out["ban"] = dict(known=bool(ban_known), banned=bool(conn.execute("SELECT 1 FROM ban_day WHERE date = ? AND symbol = ?", (day, symbol)).fetchone()),
                      list=[r["symbol"] for r in conn.execute("SELECT symbol FROM ban_day WHERE date = ? ORDER BY symbol", (day,))])
    lo_i = max(0, j0 - 5)
    near_basis = lambda j: next((cv["basis"][j] for cv in N["contracts"].values() if cv["close"][j] is not None and cv["exp"] >= N["dates"][j]), None)
    out["around"] = [dict(date=N["dates"][j], label=d_label(N["dates"][j]), close=N["c"][j], chg=N["chg"][j], vol_x50=(N["vol"][j] / N["vol50"][j]) if N["vol50"][j] else None,
                          dp=N["dp"][j], doi=N["doi"][j], cls=N["cls"][j], basis=near_basis(j), selected=(j == j0)) for j in range(lo_i, min(N["n"], j0 + 6))]
    out["supplement"] = supplement_rows(D, i)
    out["files"] = raw_files(day)
    out["deals"] = [dict(r) for r in conn.execute("SELECT * FROM deal WHERE symbol = ? AND date = ?", (symbol, day))]
    return out


def supplement_rows(D: dict, i: int) -> str:
    """The rows of the market analyst's supplement for one day (tables A1, A2/A3, A4, A7), in the same layout, so the page can show exactly what it read."""
    lot, day = D["lot"], D["dates"][i]
    dl = d_label(day)
    pad = lambda cells, widths: " | ".join(str(x).ljust(w) for x, w in zip(cells, widths))
    out = []

    def fmt(x, d=2):
        return "—" if x is None else f"{x:,.{d}f}"
    chg = D["chg"][i]
    vx = (D["vol"][i] / D["vol50"][i]) if D["vol50"][i] else None
    h1 = ["Date", "Open", "High", "Low", "Close", "Chg %", "VWAP", "Volume", "× 50d", "Delivery qty", "Delivery %"]
    r1 = [dl, fmt(D["o"][i]), fmt(D["h"][i]), fmt(D["l"][i]), fmt(D["c"][i]), "—" if chg is None else f"{chg:+.2f}", fmt(D["vwap"][i]), f"{D['vol'][i]:,.0f}",
          "—" if vx is None else f"{vx:.2f}", f"{D['dq'][i]:,.0f}", fmt(D["dp"][i])]
    w1 = [max(len(a), len(b)) for a, b in zip(h1, r1)]
    out += ["A1 Cash market   | " + pad(h1, w1), "                 | " + pad(r1, w1), ""]
    for name, v in D["contracts"].items():
        if v["close"][i] is None or v["exp"] < day:
            continue
        h = ["Date", "Open", "High", "Low", "Close", "Basis %", "OI (lots)", "OI chg (lots)", "Volume (contracts)"]
        r = [dl, fmt(v["o"][i]), fmt(v["h"][i]), fmt(v["l"][i]), fmt(v["close"][i]), "—" if v["basis"][i] is None else f"{v['basis'][i]:+.2f}", f"{v['oi'][i]:,.0f}",
             "—" if v["doi"][i] is None else f"{v['doi'][i]:+,.0f}", f"{v['vol'][i]:,.0f}"]
        w = [max(len(a), len(b)) for a, b in zip(h, r)]
        out += [f"{name} future".ljust(16) + " | " + pad(h, w), " " * 16 + " | " + pad(r, w), ""]
    cols = [n for n, v in D["contracts"].items() if v["oi"][i] is not None]
    h = ["Date"] + [f"{n} OI" for n in cols] + ["All-month OI", "Chg %", "All-month fut volume"]
    prev = D["oi_chg_pct"][i]
    r = [dl] + [f"{D['contracts'][n]['oi'][i]:,.0f}" for n in cols] + [f"{D['oi_all'][i]:,.0f}", "—" if prev is None else f"{prev:+.1f}", f"{D['fvol'][i]:,.0f}"]
    w = [max(len(a), len(b)) for a, b in zip(h, r)]
    out += ["A4 All-month OI  | " + pad(h, w), "                 | " + pad(r, w), ""]
    if D.get("sector_name"):
        h = ["Date", D["sector_name"], "Chg %", "Nifty 50", "Chg %"]
        r = [dl, fmt(D["sector"][i]), "—" if D["sector_chg"][i] is None else f"{D['sector_chg'][i]:+.2f}", fmt(D["nifty"][i]), "—" if D["nifty_chg"][i] is None else f"{D['nifty_chg'][i]:+.2f}"]
        w = [max(len(a), len(b)) for a, b in zip(h, r)]
        out += ["A7 Sector, Nifty | " + pad(h, w), "                 | " + pad(r, w)]
    return "\n".join(out).rstrip()
