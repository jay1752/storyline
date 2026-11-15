"""Own-history readings: how a stock's last 10 sessions compare with its own year, and how the market's numbers compare with theirs.

derive.py judges the window against the 20 sessions before it, the same split the agents read. That baseline moves about 9% in a typical week and sits more
than 25% from the stock's own year in half the cases, so 46% of its "heavy delivery" flags are not heavy against the year, and the fixed thresholds (delivery
1.3x, flow 5 points, return against Nifty 2 points) fire in 23%, 56% and 65% of windows. Here the same figures are read against the stock's own history, kept in
hist_day (one row per F&O stock per regular session; the importer backfills it, sync() keeps it current):

- a long yardstick for delivered shares and volume: the median 10-day average of the last 60 sessions (typ60) and of the last year (typ250), and the
  percentile of the window's average among the year's 10-day averages (pct); and, for display only, the year of delivery % (dp_*: median, 10th-90th band,
  where the last day and the window rank);
- the percentile of the window's net futures flow and of its return against Nifty among the same stock's windows of the last year;
- the heavy-day level of a single day (the year's median day), the all-month OI percentile and the near-month basis band by days to expiry.

The rules are the Smart Money Tracker's own-history rules, so the dashboard and this tab give the same numbers. History runs from the stock's latest split, bonus
or demerger day (an unadjusted previous close at 1.4x or more, or 0.71x or less, of the close), because share counts before it are not comparable, and
only regular sessions are in it. A window is complete when its 10 rows (and, for flow and return, the reference row before them) lie in that history;
a reading needs MIN_WINDOWS complete windows, else it is left out and the check keeps its fixed rule. Nothing here writes except sync().
"""
from bisect import bisect_left, bisect_right
from datetime import date

WIN = 10                 # sessions in the window
LAST_ROWS = 250          # the year each percentile ranks against
MIN_WINDOWS = 180        # complete windows a reading needs
N60 = 51                 # windows lying wholly in the last 60 sessions
PCT_HI, PCT_LO = 80, 20  # percentile bands of the flow and return checks, and of the delivery check's long reading
BREAK_HI, BREAK_LO = 1.4, 0.71
BASIS_ROWS, BASIS_MIN, BASIS_DTE = 500, 40, 2
MKT_ROWS, MKT_WEEKS = 250, 52


# ------------------------------------------------------------------------------------------------------------------------ small helpers
def median(xs):
    xs = sorted(x for x in xs if x is not None)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def quantile(xs, q):
    """Linear-interpolated quantile (0..1) of a list."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def pct_rank(sample, x):
    """100 x (values below x + half the values equal to x) / n, as a whole number; None for an empty sample."""
    s = sorted(sample)
    if not s or x is None:
        return None
    below, upto = bisect_left(s, x), bisect_right(s, x)
    return int(100.0 * (below + 0.5 * (upto - below)) / len(s) + 0.5)


def rolling_mean(vals, n=WIN):
    """Mean of the n values ending at each index; None until there are n of them or when one is missing."""
    out = [None] * len(vals)
    for j in range(n - 1, len(vals)):
        w = vals[j - n + 1:j + 1]
        if all(v is not None for v in w):
            out[j] = sum(w) / n
    return out


def ordinal(p):
    """67 -> '67th', 21 -> '21st'."""
    p = int(p)
    return f"{p}{'th' if 10 <= p % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(p % 10, 'th')}"


def r1(x):
    return None if x is None else round(x, 1)


# ------------------------------------------------------------------------------------------------------------------------ the stock's history
_rows_cache: dict[tuple, list] = {}
COLS = "date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk"


def _table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'hist_day'").fetchone() is not None


_STORED = ("SELECT c.symbol, c.date, c.prev_close, c.close, c.volume, c.delivered, g.oi_all, g.d_oi, "
           "(SELECT f.close FROM fut_day f WHERE f.symbol = c.symbol AND f.date = c.date AND f.expiry >= c.date ORDER BY f.expiry LIMIT 1) AS fclose, "
           "(SELECT f.expiry FROM fut_day f WHERE f.symbol = c.symbol AND f.date = c.date AND f.expiry >= c.date ORDER BY f.expiry LIMIT 1) AS fexp "
           "FROM cash_day c JOIN fut_agg g ON g.symbol = c.symbol AND g.date = c.date WHERE ")


def _hist_tuple(r, d: str) -> tuple:
    """One stored stock-day as a hist_day row: (symbol, date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk)."""
    ratio = (r["prev_close"] / r["close"]) if r["prev_close"] and r["close"] else None
    brk = 1 if ratio is not None and (ratio >= BREAK_HI or ratio <= BREAK_LO) else 0
    basis = 100.0 * (r["fclose"] / r["close"] - 1) if r["fclose"] and r["close"] else None
    if basis is not None and not -8 <= basis <= 8:
        basis = None
    dte = (date.fromisoformat(r["fexp"]) - date.fromisoformat(d)).days if r["fexp"] else None
    return (r["symbol"], d, r["prev_close"], r["close"], r["volume"], r["delivered"], r["oi_all"], r["d_oi"], basis, dte, brk)


def hist_rows(conn, symbol: str, before: str) -> list[dict]:
    """The stock's regular sessions before `before`, oldest first, starting at its latest split/bonus day (that day included). hist_day holds the long
    past; any stored session after its last row (a pull that has not been synced yet) is read straight from the stored tables, so the history is
    always contiguous up to the window."""
    key = (symbol, before)
    if key in _rows_cache:
        return _rows_cache[key]
    rows = [dict(r) for r in conn.execute(f"SELECT {COLS} FROM hist_day WHERE symbol = ? AND date < ? ORDER BY date", (symbol, before))] if _table(conn) else []
    after = rows[-1]["date"] if rows else ""
    keys = COLS.replace(" ", "").split(",")
    for r in conn.execute(_STORED + "c.symbol = ? AND c.date > ? AND c.date < ? ORDER BY c.date", (symbol, after, before)):
        rows.append(dict(zip(keys, _hist_tuple(r, r["date"])[1:])))
    cut = max((i for i, r in enumerate(rows) if r["brk"]), default=0)
    rows = rows[cut:]
    if len(_rows_cache) > 800:
        _rows_cache.clear()
    _rows_cache[key] = rows
    return rows


def forget() -> None:
    """Drop cached rows (after sync, or when the stored sessions change)."""
    _rows_cache.clear()


# ------------------------------------------------------------------------------------------------------------------------ buying with volume
BUY_UP, BUY_VOL_X, BUY_DQ_X, BUY_YEAR_X = 1.0, 2.0, 1.5, 1.5     # a heavy up day, as ~/fno-agents/scripts/smart_money_scan.py counts it
BUY_DAYS = 3                                                     # the last three sessions are looked at
BUY_ROWS = 330                                                   # 250 for the year's median day, 50 for volume, a few spare


def _recent_rows(conn, symbol: str, n: int = BUY_ROWS) -> list[dict]:
    """The stock's last n regular sessions (date, close, volume, delivered, brk), oldest first, from its latest split/bonus day on: hist_day, plus any stored
    session after its last row. Not cached, since the list asks for every F&O stock once (hist_rows keeps whole histories, so would double its memory)."""
    rows = [dict(r) for r in conn.execute("SELECT date, close, volume, delivered, brk FROM hist_day WHERE symbol = ? ORDER BY date DESC LIMIT ?", (symbol, n))][::-1] if _table(conn) else []
    after = rows[-1]["date"] if rows else ""
    for r in conn.execute(_STORED + "c.symbol = ? AND c.date > ? ORDER BY c.date", (symbol, after)):
        t = _hist_tuple(r, r["date"])            # (symbol, date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk)
        rows.append(dict(date=t[1], close=t[3], volume=t[4], delivered=t[5], brk=t[10]))
    cut = max((i for i, r in enumerate(rows) if r["brk"]), default=0)
    return rows[cut:]


def buying(conn, symbol: str, days: int = BUY_DAYS) -> dict | None:
    """The smart-money scan's reading of a stock's last `days` sessions. A heavy up day is a close up at least BUY_UP % on the previous regular close, volume at
    least BUY_VOL_X times its previous-50-session mean, and delivered shares at least BUY_DQ_X times their previous-20-session mean and BUY_YEAR_X times the
    median day of the previous 250 sessions (a baseline needs 30, 15 and 120 sessions, and never crosses a split, bonus or demerger). Returns the last session's
    date, price change, volume ratio, delivered ratios and delivered rupees (crore), whether it was a heavy up day, how many sessions ago the latest heavy up
    day was (0 = the last session, None = none in the window) and how many there were. A description of where money moved, not a forecast: on three years of NSE
    files such days were followed by about 0% in excess of the average stock over 3 and 10 sessions (docs/approach.md in ~/fno-agents)."""
    rows = _recent_rows(conn, symbol)
    if len(rows) < 2:
        return None
    out = []
    for j in range(max(1, len(rows) - days), len(rows)):
        r, p = rows[j], rows[j - 1]
        v50 = [x["volume"] for x in rows[max(0, j - 50):j] if x["volume"] is not None]
        d20 = [x["delivered"] for x in rows[max(0, j - 20):j] if x["delivered"] is not None]
        d250 = [x["delivered"] for x in rows[max(0, j - 250):j] if x["delivered"] is not None]
        ret = None if r["brk"] or not p["close"] or not r["close"] else 100.0 * (r["close"] / p["close"] - 1)
        vx = r["volume"] / (sum(v50) / len(v50)) if r["volume"] is not None and len(v50) >= 30 and sum(v50) else None
        dx = r["delivered"] / (sum(d20) / len(d20)) if r["delivered"] is not None and len(d20) >= 15 and sum(d20) else None
        md = median(d250) if len(d250) >= 120 else None
        yx = r["delivered"] / md if r["delivered"] is not None and md else None
        heavy = None not in (ret, vx, dx, yx) and ret >= BUY_UP and vx >= BUY_VOL_X and dx >= BUY_DQ_X and yx >= BUY_YEAR_X
        out.append(dict(date=r["date"], ret=ret, vol_x=vx, dq_x=dx, year_x=yx, heavy=heavy,
                        dlv_cr=(r["delivered"] * r["close"] / 1e7) if r["delivered"] and r["close"] else None))
    ago = next((k for k, x in enumerate(reversed(out)) if x["heavy"]), None)
    return dict(out[-1], ago=ago, days=sum(1 for x in out if x["heavy"]))


# ------------------------------------------------------------------------------------------------------------------------ the stop for a buy
STOP_BARS, STOP_ATR_N, STOP_FLOOR_ATR, STOP_MIN_DAYS = 15, 14, 1.0, 25     # ATR(14) needs 15 bars; as ~/fno-agents/scripts/smart_money_scan.py (ATR_N, STOP_FLOOR_ATR, MIN_DAYS)


def trade_lot(conn, symbol: str, day: str) -> tuple[int, str] | None:
    """(lot, expiry) of the contract one would trade on `day`: the nearest expiry with at least STOP_MIN_DAYS days left (the next month once the near month is closer than
    that, as the futures skill has it), else the furthest one listed; contracts with no open interest are skipped. NSE revises lot sizes, sometimes for far months only, so this
    can differ from derive.lot_ref (the nearest contract, the unit open interest is shown in)."""
    rows = conn.execute("SELECT expiry, lot FROM fut_day WHERE symbol = ? AND date = ? AND expiry >= ? AND oi > 0 AND lot > 0 ORDER BY expiry", (symbol, day, day)).fetchall()
    if not rows:
        return None
    d0 = date.fromisoformat(day)
    r = next((x for x in rows if (date.fromisoformat(x["expiry"]) - d0).days >= STOP_MIN_DAYS), rows[-1])
    return int(r["lot"]), r["expiry"]


def buy_stop(conn, symbol: str, day: str) -> dict | None:
    """The stop for a buy at `day`'s close and what one lot loses to it, as ~/fno-agents/scripts/smart_money_scan.py prints them: the lower of the last two stored sessions'
    lows, never closer than STOP_FLOOR_ATR x ATR(14) under the close (the mean of the last 14 true ranges). The user wants the loss per lot to come from price, not a rupee figure
    (2026-11-12). On three years of heavy up days this stop was hit within 10 sessions 33% of the time and, like every other, earned about +0.07 R per unit of risk, so it sets
    how often one is shaken out and what a lot loses, not the edge (docs/approach.md in ~/fno-agents). Returns stop, whether the ATR floor set it, ATR, the distance (rupees, %
    of the close, ATRs) and, when a contract has a lot size, the lot, its expiry, its value in rupees lakh and the loss. None unless the stock has STOP_BARS stored sessions
    ending on `day`, none of them a split, bonus or demerger day (the ranges would not be comparable)."""
    bars = [dict(r) for r in conn.execute("SELECT c.date, c.prev_close, c.high, c.low, c.close FROM cash_day c JOIN session s ON s.date = c.date "
                                          "WHERE c.symbol = ? AND c.date <= ? ORDER BY c.date DESC LIMIT ?", (symbol, day, STOP_BARS))][::-1]
    if len(bars) < STOP_BARS or bars[-1]["date"] != day or any(b[k] is None for b in bars for k in ("high", "low", "close")):
        return None
    if any(b["prev_close"] and b["close"] and not BREAK_LO < b["prev_close"] / b["close"] < BREAK_HI for b in bars):
        return None
    hi, lo, cl = [b["high"] for b in bars], [b["low"] for b in bars], [b["close"] for b in bars]
    tr = [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(1, len(bars))]
    atr = sum(tr[-STOP_ATR_N:]) / STOP_ATR_N
    if not atr > 0:
        return None
    low2, floor = min(lo[-1], lo[-2]), cl[-1] - STOP_FLOOR_ATR * atr
    stop = min(low2, floor)
    dist = cl[-1] - stop
    out = dict(stop=stop, floor=floor < low2, atr=atr, dist=dist, dist_pct=100.0 * dist / cl[-1], dist_atr=dist / atr, lot=None, expiry=None, lot_val_l=None, loss=None)
    tl = trade_lot(conn, symbol, day)
    if tl:
        out.update(lot=tl[0], expiry=tl[1], lot_val_l=tl[0] * cl[-1] / 1e5, loss=dist * tl[0])
    return out


def day_types(rows: list[dict]) -> list:
    """Day type per row: LB, SC, SB or LU from the sign of the price change against the previous row and of the fresh OI; None when either is missing."""
    out = [None] * len(rows)
    for i in range(1, len(rows)):
        a, b, d = rows[i - 1]["close"], rows[i]["close"], rows[i]["d_oi"]
        if not a or not b or d is None or b == a:
            continue
        out[i] = ("LB" if d > 0 else "SC") if b > a else ("SB" if d > 0 else "LU")
    return out


def _window_levels(series_vals, w):
    """(rolling means, end rows of complete windows) of a daily series, plus the window's own mean `w`: typ60, typ250, percentile, and how many windows."""
    R = rolling_mean(series_vals)
    E = [j for j, v in enumerate(R) if v is not None]
    E250 = E[-LAST_ROWS:]
    out = dict(n=len(E250), typ60=None, typ250=None, pct=None, x60=None, x250=None)
    if len(E) >= N60:
        out["typ60"] = median(R[j] for j in E[-N60:])
    if len(E250) >= MIN_WINDOWS:
        sample = [R[j] for j in E250]
        out["typ250"], out["pct"] = median(sample), pct_rank(sample, w)
    if w is not None:
        out["x60"] = round(w / out["typ60"], 2) if out["typ60"] else None
        out["x250"] = round(w / out["typ250"], 2) if out["typ250"] else None
    return out


def _dp_levels(rows: list[dict], D: dict, win) -> dict:
    """Delivery % (delivered shares as a share of shares traded) against the stock's own year: the median and the 10th-90th percentile band of its days, where the
    last day ranks among them, and where the window's 10-day average ranks among the year's 10-day averages. Same year as the other readings (rows since the last
    split, the last 250 rows, MIN_WINDOWS complete windows); ranks use values rounded to the one decimal the page shows. {} when the year is short."""
    dpv = [100.0 * r["delivered"] / r["volume"] if r["delivered"] is not None and r["volume"] else None for r in rows]
    R = rolling_mean(dpv)
    E = [j for j, v in enumerate(R) if v is not None][-LAST_ROWS:]
    days = [r1(v) for v in dpv[-LAST_ROWS:] if v is not None]
    if len(E) < MIN_WINDOWS or len(days) < MIN_WINDOWS:
        return {}
    in_win = [100.0 * D["dq"][i] / D["vol"][i] if D["dq"][i] is not None and D["vol"][i] else None for i in win]
    w = sum(in_win) / len(in_win) if in_win and all(v is not None for v in in_win) else None
    sample = [r1(R[j]) for j in E]
    return dict(dp_med=median(days), dp_p10=quantile(days, 0.10), dp_p90=quantile(days, 0.90), dp_typ250=median(sample), dp_w=r1(w),
                dp_pct=pct_rank(sample, r1(w)), dp_day_pct=pct_rank(days, r1(in_win[-1] if in_win else None)))


def net_flows(rows: list[dict], cls: list) -> list[tuple[int, float]]:
    """(end row, net flow in points of starting OI) for every complete window: longs and covering minus shorts and unwinding, starting OI at the row before the window."""
    out = []
    for j in range(WIN, len(rows)):
        oi0 = rows[j - WIN]["oi_all"]
        if not oi0 or oi0 <= 0:
            continue
        net = 0.0
        for i in range(j - WIN + 1, j + 1):
            c, d = cls[i], rows[i]["d_oi"]
            if c and d is not None:
                net += abs(d) if c in ("LB", "SC") else -abs(d)
        out.append((j, r1(100.0 * net / oi0)))
    return out


def rel_returns(rows: list[dict], nifty: dict) -> list[tuple[int, float]]:
    """(end row, return minus Nifty's, points) for every complete window, from the close before the window to the last close."""
    out = []
    for j in range(WIN, len(rows)):
        a, b = rows[j - WIN]["close"], rows[j]["close"]
        na, nb = nifty.get(rows[j - WIN]["date"]), nifty.get(rows[j]["date"])
        if a and b and na and nb:
            out.append((j, r1(100.0 * (b / a - 1) - 100.0 * (nb / na - 1))))
    return out


def readings(conn, symbol: str, D: dict, S: dict, nifty: dict | None = None, full: bool = False) -> dict:
    """Everything a stock's window can be read against its own history for. {} when the history table is empty or the stock has no baseline;
    otherwise a dict whose `note` says what is missing (a fixed rule stays in force for any value that is None). `full` adds the OI percentile and basis band,
    which need the per-contract detail of a full stock_series."""
    w0 = D["win0"]
    if conn is None or not w0 or not D["n"] > w0:
        return {}
    base_last, win_first = D["dates"][w0 - 1], D["dates"][w0]
    rows = hist_rows(conn, symbol, win_first)
    own: dict = dict(n_hist=len(rows), note=None, ok_long=False)
    if not rows:
        own["note"] = "no history stored for this stock"
        return own
    if rows[-1]["date"] != base_last:
        own["note"] = f"history ends {rows[-1]['date']}, the window starts {win_first}"
        return own
    brk_in = next((D["dates"][i] for i in range(w0, D["n"]) if (D.get("brk") or [])[i:i + 1] == [True]), None)
    if brk_in:
        own["note"] = f"a split, bonus or demerger on {brk_in} falls inside the window, so earlier figures are not comparable"
        return own
    first = rows[0]
    own["since"] = first["date"] if first["brk"] else None
    win = range(w0, D["n"])
    dq_w = [D["dq"][i] for i in win if D["dq"][i] is not None]
    vol_w = [D["vol"][i] for i in win if D["vol"][i] is not None]
    w_dq = sum(dq_w) / len(dq_w) if len(dq_w) == len(win) else None
    w_vol = sum(vol_w) / len(vol_w) if len(vol_w) == len(win) else None

    dl = _window_levels([r["delivered"] for r in rows], w_dq)
    own.update(typ60=dl["typ60"], typ250=dl["typ250"], x60=dl["x60"], x250=dl["x250"], pct=dl["pct"], n_win=dl["n"], w_dq=w_dq)
    vl = _window_levels([r["volume"] for r in rows], w_vol)
    own.update(vol_typ60=vl["typ60"], vol_typ250=vl["typ250"], vol_x60=vl["x60"], vol_x250=vl["x250"], vol_pct=vl["pct"])
    days = [r["delivered"] for r in rows[-LAST_ROWS:] if r["delivered"] is not None]
    own["med250_day"] = median(days) if days else None
    own["ok_long"] = own["pct"] is not None and own["med250_day"] is not None
    own.update(_dp_levels(rows, D, win))     # display only: no check reads it

    cls = day_types(rows)
    fl = net_flows(rows, cls)[-LAST_ROWS:]
    own["flow_n"] = len(fl)
    net_w = S.get("net_flow")
    own["flow_new"] = S.get("fno_since")     # joined F&O inside the window or baseline: its flow is measured from a small first day, so it is not ranked against its own history
    if len(fl) >= MIN_WINDOWS and net_w is not None and not own["flow_new"]:
        own["flow_pct"] = pct_rank([v for _, v in fl], r1(net_w))
    rl = rel_returns(rows, nifty or {})[-LAST_ROWS:]
    own["rel_n"] = len(rl)
    rel_w = S.get("rel_nifty")
    if len(rl) >= MIN_WINDOWS and rel_w is not None:
        own["rel_pct"] = pct_rank([v for _, v in rl], r1(rel_w))

    if full:
        oi_year = [r["oi_all"] for r in rows[-LAST_ROWS:] if r["oi_all"]]
        oi_now = (D["oi_all"][-1] or 0) * D["lot"] if D.get("oi_all") else 0
        if len(oi_year) >= 120 and oi_now:
            own["oi_pct"], own["oi_n"] = pct_rank(oi_year, oi_now), len(oi_year)
        near = next(((nm, v) for nm, v in sorted(D.get("contracts", {}).items(), key=lambda kv: kv[1]["exp"]) if v["exp"] >= D["last"] and v["basis"][-1] is not None), None)
        if near:
            dte0 = (date.fromisoformat(near[1]["exp"]) - date.fromisoformat(D["last"])).days
            sample = [r["basis"] for r in rows[-BASIS_ROWS:] if r["basis"] is not None and r["dte"] is not None and abs(r["dte"] - dte0) <= BASIS_DTE]
            if len(sample) >= BASIS_MIN:
                own["basis"] = dict(contract=near[0], now=near[1]["basis"][-1], dte=dte0, n=len(sample), p25=quantile(sample, 0.25), p50=quantile(sample, 0.5), p75=quantile(sample, 0.75))
    if not own["ok_long"]:
        own["note"] = f"{len(rows)} sessions of history" + (f" since the {first['date']} split or bonus" if first["brk"] else "") + f"; a year's readings need {MIN_WINDOWS + WIN - 1}"
    return own


def basis_band(conn, symbol: str, D: dict) -> list | None:
    """Per displayed day, (25th percentile, 75th percentile, that day's near-month expiry) of the stock's own near-month basis at that day's days-to-expiry
    (+-2 days), for the chart's shading; an entry is None where the history is too short. The expiry says which contract the band describes."""
    rows = hist_rows(conn, symbol, D["dates"][0])
    sample_rows = [r for r in rows[-BASIS_ROWS:] if r["basis"] is not None and r["dte"] is not None]
    if len(sample_rows) < BASIS_MIN:
        return None
    out = []
    for i, d in enumerate(D["dates"]):
        near = next(((nm, v) for nm, v in sorted(D["contracts"].items(), key=lambda kv: kv[1]["exp"]) if v["exp"] >= d and v["close"][i] is not None), None)
        if not near:
            out.append(None)
            continue
        dte = (date.fromisoformat(near[1]["exp"]) - date.fromisoformat(d)).days
        s = [r["basis"] for r in sample_rows if abs(r["dte"] - dte) <= BASIS_DTE]
        out.append((quantile(s, 0.25), quantile(s, 0.75), near[1]["exp"]) if len(s) >= BASIS_MIN else None)
    return out


# ------------------------------------------------------------------------------------------------------------------------ the market's own history
def market_context(conn, last: str) -> dict:
    """Percentiles of the market numbers the pages show, against the last year: {name: dict(value, pct, n, text)}. Missing names mean too little history."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mkt_hist'").fetchone() is None:
        return {}
    rows = [dict(r) for r in conn.execute("SELECT * FROM mkt_hist WHERE date <= ? ORDER BY date DESC LIMIT ?", (last, MKT_ROWS + 12))][::-1]
    out: dict = {}
    if not rows:
        return out

    def rolling_sum(key, mean=False):
        vals = [r[key] for r in rows]
        res = []
        for j in range(WIN - 1, len(vals)):
            w = vals[j - WIN + 1:j + 1]
            res.append((sum(w) / (WIN if mean else 1)) if all(v is not None for v in w) else None)
        return res

    for name, key, mean in (("fii10", "fii_cash", False), ("dii10", "dii_cash", False), ("bull10", "bull_share", True)):
        s = rolling_sum(key, mean)
        cur, hist = (s[-1] if s else None), [v for v in s[-MKT_ROWS:] if v is not None]
        if cur is not None and len(hist) >= 120:
            out[name] = dict(value=cur, pct=pct_rank(hist, cur), n=len(hist))
    vix = [r["vix"] for r in rows if r["vix"] is not None]
    if vix and rows[-1]["vix"] is not None and len(vix) >= 120:
        out["vix"] = dict(value=rows[-1]["vix"], pct=pct_rank(vix[-MKT_ROWS:], rows[-1]["vix"]), n=len(vix[-MKT_ROWS:]))
    # positions are weekly in the older history: one value per ISO week (the last of it), the last 52 weeks
    wk = conn.execute("SELECT date, fii_stk_net, fii_idx_ls FROM mkt_hist WHERE date <= ? AND (fii_stk_net IS NOT NULL OR fii_idx_ls IS NOT NULL) ORDER BY date", (last,)).fetchall()
    for name, col in (("fii_stk", 1), ("fii_ls", 2)):
        byweek: dict = {}
        for r in wk:
            if r[col] is not None:
                byweek[date.fromisoformat(r["date"]).isocalendar()[:2]] = r[col]
        vals = list(byweek.values())[-MKT_WEEKS:]
        latest = next((r[col] for r in reversed(wk) if r[col] is not None), None)
        if latest is not None and len(vals) >= 26:
            out[name] = dict(value=latest, pct=pct_rank(vals, latest), n=len(vals))
    return out


def ctx_text(c: dict | None, what: str = "the last year") -> str:
    return "" if not c or c.get("pct") is None else f"{ordinal(c['pct'])} percentile of {what}"


# ------------------------------------------------------------------------------------------------------------------------ keeping it current
def sync(conn, dates: list[str] | None = None) -> int:
    """Copy stored sessions into hist_day (per F&O stock) and mkt_hist (the market), so the history grows with each pull. Without `dates`, every stored session.
    An older non-null value (the importer's) is kept where the stored session has none (a stock's first stored day has no fresh OI). Returns the rows written."""
    if not _table(conn):
        return 0
    days = dates or [r["date"] for r in conn.execute("SELECT date FROM session ORDER BY date")]
    n = 0
    for d in days:
        batch = [_hist_tuple(r, d) for r in conn.execute(_STORED + "c.date = ?", (d,))]
        conn.executemany(
            "INSERT INTO hist_day (symbol, date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(symbol, date) DO UPDATE SET prev_close = excluded.prev_close, close = excluded.close, volume = excluded.volume, delivered = excluded.delivered, "
            "oi_all = excluded.oi_all, d_oi = COALESCE(excluded.d_oi, hist_day.d_oi), basis = COALESCE(excluded.basis, hist_day.basis), "
            "dte = COALESCE(excluded.dte, hist_day.dte), brk = excluded.brk", batch)
        n += len(batch)
        m = conn.execute("SELECT * FROM market_day WHERE date = ?", (d,)).fetchone()
        ix = {r["name"]: r["close"] for r in conn.execute("SELECT name, close FROM index_day WHERE date = ? AND name IN ('Nifty 50', 'India VIX')", (d,))}
        cls = {r["cls"]: r["n"] for r in conn.execute("SELECT cls, COUNT(*) AS n FROM fut_agg WHERE date = ? AND cls IS NOT NULL GROUP BY cls", (d,))}
        typed = sum(cls.values())
        bull = round(100.0 * (cls.get("LB", 0) + cls.get("SC", 0)) / typed, 2) if typed >= 50 else None
        stk = (m["fii_stk_long"] - m["fii_stk_short"]) if m and m["fii_stk_long"] is not None and m["fii_stk_short"] is not None else None
        ls = (m["fii_idx_long"] / m["fii_idx_short"]) if m and m["fii_idx_long"] is not None and m["fii_idx_short"] else None
        conn.execute(
            "INSERT INTO mkt_hist (date, nifty, vix, fii_cash, dii_cash, fii_stk_net, fii_idx_ls, bull_share) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET nifty = COALESCE(excluded.nifty, mkt_hist.nifty), vix = COALESCE(excluded.vix, mkt_hist.vix), "
            "fii_cash = COALESCE(excluded.fii_cash, mkt_hist.fii_cash), dii_cash = COALESCE(excluded.dii_cash, mkt_hist.dii_cash), "
            "fii_stk_net = COALESCE(excluded.fii_stk_net, mkt_hist.fii_stk_net), fii_idx_ls = COALESCE(excluded.fii_idx_ls, mkt_hist.fii_idx_ls), "
            "bull_share = COALESCE(excluded.bull_share, mkt_hist.bull_share)",
            (d, ix.get("Nifty 50"), ix.get("India VIX"), m["fii_cash"] if m else None, m["dii_cash"] if m else None, stk, ls, bull))
    forget()
    return n
