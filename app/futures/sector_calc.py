"""Sector money flow: every reading on the tab, worked out from the stored rows when the page is built (and kept until the data changes).

Two grids. NSE's industries split the Nifty 500 with no overlap (and are the names NSDL's FPI file uses); the sector indices lie over them and overlap.
For each group the page answers three questions at two speeds (futures: 1 and 3 months; the cash book: 6 and 12 months):

    which sector    return against the Nifty 500, the rotation reading, share of market turnover, delivery, futures positioning, flow scores, FPI money
    which stocks    contribution (weight x return), the equal-weight gap, the member table
    how strong      breadth, the reading against the sector's own year, how long it has ranked high, and what one stock or one day is doing to it

What each number may claim (research, 31 Dec 2026): only return against the market over 1 to 12 months has published support as a predictor.
Breadth, delivery, futures buildup and FPI flows describe where money has gone. So there is no combined score here: the ranks stand side by side.
"""
from __future__ import annotations

import math
import re
import threading

import numpy as np
import pandas as pd

from app.futures import sector_src as src
from app.futures import store

WINDOWS = {"d1": 1, "w1": 5, "m1": 21, "m3": 63, "m6": 126, "m12": 252}
KEEP = 560            # sessions loaded: a year of readings, each needing up to a year behind it
FLOW_N = 10
HEAVY_X = 1.5         # a member's 10-session delivered shares against its own earlier 60-session median
_lock = threading.Lock()
_cache: dict = {}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _f(x, nd=2):
    """A plain float for the template, or None."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, nd)


def _pct_rank(series: pd.Series, n: int = 252):
    """Where the last value sits among the last n values of its own series, 0 to 100."""
    s = series.dropna().iloc[-n:]
    if len(s) < 60:
        return None
    return int(round(100 * (s <= s.iloc[-1]).mean()))


# ---------------------------------------------------------------------------------------------------------------- loading
def _load(conn) -> dict:
    eq = pd.read_sql_query("SELECT symbol, date, prev_close, close, vwap, volume, delivered FROM eq_hist WHERE date >= (SELECT MIN(date) FROM "
                           "(SELECT DISTINCT date FROM eq_hist ORDER BY date DESC LIMIT ?))", conn, params=(KEEP,))
    if eq.empty:
        return {}
    ret = (eq["close"] / eq["prev_close"] - 1).where(eq["prev_close"] > 0)
    eq = eq.assign(ret=ret.clip(-0.4, 0.4), turn=eq["vwap"].fillna(eq["close"]) * eq["volume"] / 1e7)
    R = eq.pivot(index="date", columns="symbol", values="ret").sort_index()
    T = eq.pivot(index="date", columns="symbol", values="turn").sort_index()
    D = eq.pivot(index="date", columns="symbol", values="delivered").sort_index()
    C = eq.pivot(index="date", columns="symbol", values="close").sort_index()
    P = (1 + R.fillna(0)).cumprod().where(R.notna())                      # a price line free of splits and bonuses (NSE's previous close is adjusted)
    dates = list(R.index)

    ih = pd.read_sql_query("SELECT name, date, close, pe, pb, div_yield FROM index_hist WHERE date >= ?", conn, params=(dates[0],))
    IX = ih.pivot(index="date", columns="name", values="close").reindex(dates).ffill() if not ih.empty else pd.DataFrame(index=dates)

    fh = pd.read_sql_query("SELECT symbol, date, prev_close, close, oi_all, d_oi FROM hist_day WHERE date >= ?", conn, params=(dates[0],))
    F = {}
    if not fh.empty:
        fh["flow"] = fh["d_oi"] * fh["close"] / 1e7                       # fresh open interest in rupees crore
        fh["oiv"] = fh["oi_all"] * fh["close"] / 1e7
        fh["up"] = np.sign(fh["close"] - fh["prev_close"])
        for k in ("flow", "oiv", "up", "oi_all", "d_oi"):
            F[k] = fh.pivot(index="date", columns="symbol", values=k).reindex(dates)

    stocks = {r["symbol"]: dict(r) for r in conn.execute("SELECT symbol, name, industry, weight FROM sector_stock")}
    members: dict[str, dict[str, float | None]] = {}
    for r in conn.execute("SELECT index_name, symbol, weight FROM index_member"):
        members.setdefault(r["index_name"], {})[r["symbol"]] = r["weight"]
    last = dates[-1]
    sd = conn.execute("SELECT MAX(date) FROM score_day").fetchone()[0]
    scores = {r["symbol"]: r["score"] for r in conn.execute("SELECT symbol, score FROM score_day WHERE date = ?", (sd,))} if sd else {}
    cls = {r["symbol"]: r["cls"] for r in conn.execute("SELECT symbol, cls FROM fut_agg WHERE date = (SELECT MAX(date) FROM fut_agg)")}
    expiries = [r[0] for r in conn.execute("SELECT DISTINCT expiry FROM fut_day WHERE expiry <= ? ORDER BY expiry", (last,))]
    fpi = pd.read_sql_query("SELECT sector, period_end, published, equity_net, equity_auc FROM fpi_sector ORDER BY period_end", conn)
    val = ih[ih["pe"].notna()] if not ih.empty else ih
    val_long = pd.read_sql_query("SELECT name, date, pe, pb, div_yield FROM index_hist WHERE pe IS NOT NULL", conn)
    it = pd.read_sql_query("SELECT name, date, turnover_cr FROM index_turn", conn)
    return dict(R=R, T=T, D=D, C=C, P=P, IX=IX, F=F, dates=dates, last=last, stocks=stocks, members=members, scores=scores, score_date=sd, cls=cls,
                expiries=expiries, fpi=fpi, val=val_long, it=it)


def _groups(L: dict) -> list[dict]:
    cols = set(L["R"].columns)
    out = []
    by_ind: dict[str, dict] = {}
    for s, r in L["stocks"].items():
        if s in cols and r["industry"]:
            by_ind.setdefault(r["industry"], {})[s] = r["weight"]
    for name, m in sorted(by_ind.items()):
        out.append(dict(key=slug(name), name=name, kind="industry", members=m, index=None))
    for name in src.LAYER_NAMES:
        m = {s: w for s, w in (L["members"].get(name) or {}).items() if s in cols}
        if len(m) >= 3:
            out.append(dict(key=slug(name), name=name, kind="index", members=m, index=name if name in L["IX"].columns else None))
    for g in out:
        w = {s: (v if v else (L["stocks"].get(s) or {}).get("weight")) for s, v in g["members"].items()}
        floor = min([v for v in w.values() if v] or [1.0]) * 0.5            # a member with no published weight gets half the smallest one
        w = {s: (v if v else floor) for s, v in w.items()}
        tot = sum(w.values()) or 1.0
        g["w"] = pd.Series({s: v / tot for s, v in w.items()})
    return out


# ---------------------------------------------------------------------------------------------------------------- one group
def _series(L: dict, g: dict) -> tuple[pd.Series, pd.Series]:
    """Daily returns of the group: cap-weighted (the index itself where its history is stored, else today's weights over the members) and equal-weighted."""
    R = L["R"][list(g["w"].index)]
    w = g["w"]
    cw = (R * w).sum(axis=1) / (R.notna() * w).sum(axis=1).replace(0, np.nan)
    if g["index"]:
        ix = L["IX"][g["index"]].pct_change()
        if ix.notna().sum() > 300:
            cw = ix.where(ix.notna(), cw)
    return cw, R.mean(axis=1)


def _ret(r: pd.Series, n: int):
    r = r.iloc[-n:]
    return float((1 + r.fillna(0)).prod() - 1) * 100 if len(r) == n and r.notna().sum() >= max(1, int(0.8 * n)) else None


def _rotation(level: pd.Series, bench: pd.Series, fast: int, slow: int, lag: int, step: int, pts: int = 7) -> dict | None:
    """A home-built rotation reading (the published charts' formula is proprietary): x is the smoothed line of sector/market against its own slow
    average (100 = in line), y is how much x has moved over `lag` sessions (100 = unchanged). The trail is the last few points, oldest first."""
    rs = (level / bench).dropna()
    if len(rs) < slow + lag + 5:
        return None
    x = 100 * rs.ewm(span=fast, adjust=False).mean() / rs.rolling(slow).mean()
    y = 100 * x / x.shift(lag)
    xy = pd.concat([x, y], axis=1).dropna()
    if xy.empty:
        return None
    trail = xy.iloc[::-1].iloc[::step].iloc[:pts].iloc[::-1]
    xv, yv = float(xy.iloc[-1, 0]), float(xy.iloc[-1, 1])
    quad = "Leading" if xv >= 100 and yv >= 100 else "Weakening" if xv >= 100 else "Improving" if yv >= 100 else "Lagging"
    return dict(x=round(xv, 2), y=round(yv, 2), quad=quad, trail=[[round(float(a), 2), round(float(b), 2)] for a, b in trail.values])


def _futures(L: dict, syms: list[str], n: int = FLOW_N) -> dict | None:
    F = L["F"]
    syms = [s for s in syms if F and s in F["flow"].columns]
    if not syms:
        return None
    flow, up, oiv = F["flow"][syms], F["up"][syms], F["oiv"][syms]
    lb = flow.where((flow > 0) & (up > 0)).sum(axis=1)
    sb = flow.where((flow > 0) & (up < 0)).sum(axis=1)
    sc = -flow.where((flow < 0) & (up > 0)).sum(axis=1)
    lu = -flow.where((flow < 0) & (up < 0)).sum(axis=1)
    net = lb + sc - sb - lu
    if flow.iloc[-n:].notna().sum().sum() == 0:
        return None
    start = float(oiv.shift(n).iloc[-1].sum()) or float("nan")
    t = lambda s: float(s.iloc[-n:].sum())  # noqa: E731
    daily = net.iloc[-20:]
    span = L["dates"][-n:]
    by = (flow.iloc[-n:].abs() * up.iloc[-n:]).sum()                       # each stock's bull minus bear rupees: an up day is bullish whether longs came or shorts left
    top = by.abs().max() / by.abs().sum() * 100 if by.abs().sum() else None
    day_share = net.iloc[-n:].abs().max() / net.iloc[-n:].abs().sum() * 100 if net.iloc[-n:].abs().sum() else None
    return dict(n=len(syms), lb=_f(t(lb), 0), sc=_f(t(sc), 0), sb=_f(t(sb), 0), lu=_f(t(lu), 0), net=_f(t(net), 0), start=_f(start, 0),
                net_pct=_f(t(net) / start * 100), lb_pct=_f(t(lb) / start * 100), sc_pct=_f(t(sc) / start * 100), sb_pct=_f(t(sb) / start * 100),
                lu_pct=_f(t(lu) / start * 100), pos10=int((daily.iloc[-10:] > 0).sum()), pos20=int((daily > 0).sum()),
                expiry=next((e for e in L["expiries"] if span[0] < e <= span[-1]), None), top_stock=_f(top, 0), top_day=_f(day_share, 0),
                oi_chg=_f(float(flow.iloc[-n:].sum().sum()) / start * 100) if start == start and start else None,
                pct=_pct_rank((net.rolling(n).sum() / oiv.shift(n).sum(axis=1).replace(0, np.nan) * 100)))


def _group(L: dict, g: dict, bench_r: pd.Series, bench_lv: pd.Series, T_all: pd.Series) -> dict:
    syms = list(g["w"].index)
    cw, ew = _series(L, g)
    level = (1 + cw.fillna(0)).cumprod()
    out = dict(key=g["key"], name=g["name"], kind=g["kind"], n=len(syms), official=bool(g["index"]))
    P, R = L["P"][syms], L["R"][syms]

    # ---- return against the market
    out["ret"] = {k: _f(_ret(cw, n)) for k, n in WINDOWS.items()}
    out["ew"] = {k: _f(_ret(ew, n)) for k, n in WINDOWS.items()}
    out["rs"] = {}
    for k, n in WINDOWS.items():
        a, b = _ret(cw, n), _ret(bench_r, n)
        out["rs"][k] = _f(a - b) if a is not None and b is not None else None
    ex = (cw - bench_r)
    roll = ex.rolling(21).sum() * 100
    out["rs_pct"] = _pct_rank(roll)                                         # the 1-month excess against the sector's own year
    vol = float(ex.iloc[-63:].std() * math.sqrt(21) * 100) if ex.iloc[-63:].notna().sum() > 40 else None
    out["rs_z"] = _f(out["rs"]["m1"] / vol) if vol and out["rs"]["m1"] is not None else None
    out["ew_gap"] = _f(out["ew"]["m1"] - out["ret"]["m1"]) if out["ew"]["m1"] is not None and out["ret"]["m1"] is not None else None
    out["rot_d"] = _rotation(level, bench_lv, fast=10, slow=63, lag=10, step=2)
    out["rot_w"] = _rotation(level, bench_lv, fast=25, slow=200, lag=25, step=5)
    rs_line = (level / bench_lv).iloc[-63:]
    out["spark"] = [round(float(v), 4) for v in (rs_line / rs_line.iloc[0] * 100).values] if len(rs_line) == 63 else []

    # ---- breadth
    last = P.iloc[-1]
    have = last.notna()
    nb = int(have.sum()) or 1
    br = {}
    for n in (20, 50, 200):
        ma = P.rolling(n, min_periods=int(n * 0.8)).mean().iloc[-1]
        ok = ma.notna() & have
        br[f"a{n}"] = _f(100 * (last[ok] > ma[ok]).mean(), 0) if ok.sum() else None
    hi = P.rolling(252, min_periods=120).max().iloc[-1]
    lo = P.rolling(252, min_periods=120).min().iloc[-1]
    br["hi"] = int((last >= hi * 0.999).sum())
    br["lo"] = int((last <= lo * 1.001).sum())
    br["near_hi"] = _f(100 * (last >= hi * 0.95).sum() / nb, 0)
    br["up"] = int((R.iloc[-1] > 0).sum())
    br["down"] = int((R.iloc[-1] < 0).sum())
    a50 = (P > P.rolling(50, min_periods=40).mean()).where(P.notna())
    br["a50_prev"] = _f(100 * a50.iloc[-11].mean(), 0) if len(a50) > 11 else None       # the same reading 10 sessions ago
    br["a50_pct"] = _pct_rank(a50.mean(axis=1) * 100)
    out["breadth"] = br

    # ---- turnover: the sector's share of the market's traded value
    share = (L["T"][syms].sum(axis=1) / T_all * 100)
    s10, s60 = share.rolling(10).mean(), share.rolling(60).mean()
    out["turn"] = dict(share=_f(s10.iloc[-1]), base=_f(s60.iloc[-1]), x=_f(s10.iloc[-1] / s60.iloc[-1]) if s60.iloc[-1] else None, pct=_pct_rank(s10),
                       cr=_f(L["T"][syms].iloc[-10:].sum(axis=1).mean(), 0))

    # ---- delivery: how many members are being taken home heavily against their own normal, and whether their price is up or down
    Dm = L["D"][syms]
    d10 = Dm.rolling(10, min_periods=8).mean().iloc[-1]
    base = Dm.rolling(60, min_periods=40).median().shift(10).iloc[-1]
    ratio = (d10 / base).replace([np.inf, -np.inf], np.nan)
    r10 = (P.iloc[-1] / P.shift(10).iloc[-1] - 1)
    heavy = ratio >= HEAVY_X
    nd = int(ratio.notna().sum()) or 1
    out["deliv"] = dict(up=_f(100 * (heavy & (r10 > 0)).sum() / nd, 0), down=_f(100 * (heavy & (r10 <= 0)).sum() / nd, 0), median=_f(ratio.median()),
                        n=nd)

    # ---- futures positioning and the flow scores, F&O members only
    out["fut"] = _futures(L, syms)
    sc = [L["scores"][s] for s in syms if s in L["scores"]]
    out["score"] = dict(n=len(sc), in_=_f(100 * sum(1 for x in sc if x >= 2) / len(sc), 0), out=_f(100 * sum(1 for x in sc if x <= -2) / len(sc), 0),
                        median=_f(float(np.median(sc)), 1)) if sc else None

    # ---- which stocks: contribution over a month and a week
    out["contrib"] = {}
    for k in ("w1", "m1", "m3"):
        n = WINDOWS[k]
        r = ((1 + R.iloc[-n:].fillna(0)).prod() - 1) * 100
        c = (r * g["w"]).dropna().sort_values()
        total = float(c.sum())
        side = c[c > 0] if total >= 0 else c[c < 0]
        top = side.abs().sort_values(ascending=False)
        out["contrib"][k] = dict(total=_f(total), top2=_f(100 * top.iloc[:2].sum() / top.sum(), 0) if top.sum() else None,
                                 leaders=[dict(symbol=s, c=_f(c[s]), r=_f(r[s], 1)) for s in top.index[:3]],
                                 drags=[dict(symbol=s, c=_f(c[s]), r=_f(r[s], 1)) for s in (c[c < 0] if total >= 0 else c[c > 0]).abs().sort_values(ascending=False).index[:2]])
    out["_level"], out["_cw"] = level, cw
    return out


# ---------------------------------------------------------------------------------------------------------------- the whole page
def _fpi(L: dict, groups: list[dict]) -> dict:
    f = L["fpi"]
    if f.empty:
        return {}
    f = f.assign(k=f["sector"].map(src.norm_sector))
    periods = sorted(f["period_end"].unique())
    last = periods[-1]
    pub = f[f["period_end"] == last]["published"].dropna()
    by = {}
    for k, d in f.groupby("k"):
        d = d.sort_values("period_end")
        net = d["equity_net"].fillna(0).values
        sign = np.sign(net[-1])
        streak = 0
        for v in net[::-1]:
            if np.sign(v) == sign and sign != 0:
                streak += 1
            else:
                break
        auc = d["equity_auc"].iloc[-1]
        by[k] = dict(sector=d["sector"].iloc[-1], net=_f(net[-1], 0), pct=_f(net[-1] / auc * 100) if auc else None, streak=int(streak * sign),
                     net6=_f(net[-6:].sum(), 0), pct6=_f(net[-6:].sum() / auc * 100) if auc else None, auc=_f(auc, 0),
                     last=[_f(v, 0) for v in net[-8:]], share=None)
    tot = sum(v["auc"] or 0 for k, v in by.items() if "total" not in k)
    for k, v in by.items():
        v["share"] = _f((v["auc"] or 0) / tot * 100, 1) if tot else None
    return dict(period=last, published=pub.iloc[0] if len(pub) else None, by=by, periods=periods[-8:], n=len(periods))


def _valuation(L: dict, name: str) -> dict | None:
    v = L["val"]
    d = v[v["name"] == name].sort_values("date") if not v.empty else v
    if d.empty:
        return None
    last = d.iloc[-1]
    five = d.iloc[-1250:]
    rank = lambda col: int(round(100 * (five[col] <= last[col]).mean())) if len(five) > 250 and last[col] == last[col] else None  # noqa: E731
    return dict(pe=_f(last["pe"], 1), pb=_f(last["pb"], 2), dy=_f(last["div_yield"], 2), pe_pct=rank("pe"), pb_pct=rank("pb"), years=round(len(five) / 250, 1),
                pe_med=_f(five["pe"].median(), 1), date=last["date"])


def _persistence(rows: list[dict], bench_lv: pd.Series, weeks: int = 26) -> None:
    """Weeks (counted back from now, 5 sessions each) the group has stayed in the top third, or the bottom third, of its grid on 3-month return against the market."""
    for kind in ("industry", "index"):
        gs = [r for r in rows if r["kind"] == kind]
        if len(gs) < 6:
            continue
        lv = pd.DataFrame({r["key"]: r["_level"] for r in gs})
        ex = (lv / lv.shift(63) - 1).sub(bench_lv / bench_lv.shift(63) - 1, axis=0)
        pts = ex.iloc[::-1].iloc[::5].iloc[:weeks]
        rk = pts.rank(axis=1, ascending=False)
        third = max(1, len(gs) // 3)
        for r in gs:
            top = (rk[r["key"]] <= third).values
            bot = (rk[r["key"]] > len(gs) - third).values
            r["weeks_top"] = int(np.argmin(top)) if not top.all() else len(top)
            r["weeks_bot"] = int(np.argmin(bot)) if not bot.all() else len(bot)
            r["rank_trail"] = [int(x) if x == x else None for x in rk[r["key"]].values[:12][::-1]]


def _rank(rows: list[dict]) -> None:
    for kind in ("industry", "index"):
        gs = [r for r in rows if r["kind"] == kind]
        for k in WINDOWS:
            order = sorted([r for r in gs if r["rs"][k] is not None], key=lambda r: -r["rs"][k])
            for i, r in enumerate(order, 1):
                r.setdefault("rank", {})[k] = i
            for r in gs:
                r.setdefault("rank", {}).setdefault(k, None)
        for r in gs:
            r["of"] = len(gs)


def _read(r: dict) -> list[str]:
    """Plain-word lines for one sector: what the numbers describe, with the caution where one stock or one day carries the reading."""
    out = []
    m1, m3 = r["rs"]["m1"], r["rs"]["m3"]
    if m1 is not None:
        out.append(f"{'Ahead of' if m1 >= 0 else 'Behind'} the Nifty 500 by {abs(m1):.1f} points over a month"
                   + (f" and {'ahead' if m3 >= 0 else 'behind'} by {abs(m3):.1f} over three" if m3 is not None else "")
                   + (f"; rank {r['rank']['m1']} of {r['of']}." if r["rank"].get("m1") else "."))
    b = r["breadth"]
    if b.get("a50") is not None:
        width = "broad" if b["a50"] >= 65 else "narrow" if b["a50"] <= 35 else "mixed"
        out.append(f"Breadth is {width}: {b['a50']:.0f}% of members above their 50-day average"
                   + (f" ({b['a50_prev']:.0f}% ten sessions ago)" if b.get("a50_prev") is not None else "") + f", {b['hi']} at a 52-week high.")
    c = r["contrib"]["m1"]
    if c["leaders"] and c["top2"] is not None:
        names = " and ".join(x["symbol"] for x in c["leaders"][:2])
        out.append(f"{names} supplied {c['top2']:.0f}% of the month's {'rise' if (c['total'] or 0) >= 0 else 'fall'}"
                   + (": a one- or two-stock move." if c["top2"] >= 60 and r["n"] > 5 else "."))
    f = r["fut"]
    if f and f["net_pct"] is not None:
        out.append(f"Futures, 10 sessions: fresh longs {f['lb_pct']:.1f}% of starting open interest, short covering {f['sc_pct']:.1f}%, fresh shorts "
                   f"{f['sb_pct']:.1f}%, long unwinding {f['lu_pct']:.1f}%: net {f['net_pct']:+.1f}." + "")
    d = r["deliv"]
    if d["up"] is not None and (d["up"] or d["down"]):
        out.append(f"Heavy delivery in {d['up']:.0f}% of members with price up and {d['down']:.0f}% with price down.")
    p = r.get("fpi")
    if p and p["net"] is not None:
        out.append(f"FPIs {'bought' if p['net'] >= 0 else 'sold'} ₹{abs(p['net']):,.0f} cr in the last fortnight"
                   + (f", the {abs(p['streak'])}{'st' if abs(p['streak']) == 1 else 'nd' if abs(p['streak']) == 2 else 'rd' if abs(p['streak']) == 3 else 'th'} in a row that way." if abs(p["streak"]) >= 2 else "."))
    return out


def _members(L: dict, g: dict, row: dict) -> list[dict]:
    syms = list(g["w"].index)
    P, R, T, D = L["P"][syms], L["R"][syms], L["T"][syms], L["D"][syms]
    last = P.iloc[-1]
    ma50, ma200 = P.rolling(50, min_periods=40).mean().iloc[-1], P.rolling(200, min_periods=160).mean().iloc[-1]
    hi = P.rolling(252, min_periods=120).max().iloc[-1]
    ratio = D.rolling(10, min_periods=8).mean().iloc[-1] / D.rolling(60, min_periods=40).median().shift(10).iloc[-1]
    t10 = T.iloc[-10:].mean()
    tshare = t10 / t10.sum() * 100
    F = L["F"]
    out = []
    for s in syms:
        r = {k: _f(_ret(R[s], n), 1) for k, n in WINDOWS.items()}
        st = L["stocks"].get(s) or {}
        m = dict(symbol=s, name=st.get("name") or s, industry=st.get("industry"), w=_f(g["w"][s] * 100, 1), ret=r, close=_f(L["C"][s].iloc[-1]),
                 vs=_f(r["m1"] - row["ret"]["m1"], 1) if r["m1"] is not None and row["ret"]["m1"] is not None else None,
                 c1=_f(r["m1"] * g["w"][s]) if r["m1"] is not None else None, tshare=_f(tshare[s], 1), deliv=_f(ratio[s]),
                 a50=bool(last[s] > ma50[s]) if ma50[s] == ma50[s] and last[s] == last[s] else None,
                 a200=bool(last[s] > ma200[s]) if ma200[s] == ma200[s] and last[s] == last[s] else None,
                 off_hi=_f((last[s] / hi[s] - 1) * 100, 1) if hi[s] == hi[s] and last[s] == last[s] else None,
                 fno=bool(F and s in F["flow"].columns and F["flow"][s].iloc[-20:].notna().any()), score=L["scores"].get(s), cls=L["cls"].get(s))
        if m["fno"]:
            fl, up, oiv = F["flow"][s].iloc[-FLOW_N:], F["up"][s].iloc[-FLOW_N:], F["oiv"][s]
            start = oiv.shift(FLOW_N).iloc[-1]
            net = (fl.abs() * up).sum()
            oi = F["oi_all"][s]
            m["net_pct"] = _f(net / start * 100, 1) if start and start == start else None
            base = oi.shift(FLOW_N).iloc[-1]
            m["oi_chg"] = _f(F["d_oi"][s].iloc[-FLOW_N:].sum() / base * 100, 1) if base and base == base else None    # fresh positions, so an expiry does not count as selling
        out.append(m)
    out.sort(key=lambda m: -(m["c1"] if m["c1"] is not None else -1e9))
    return out


def build(conn) -> dict:
    """Everything the tab shows. Kept in memory until a new session, a new score date or a new map arrives."""
    sig = (conn.execute("SELECT MAX(date), COUNT(*) FROM eq_hist").fetchone()[:], conn.execute("SELECT MAX(date) FROM score_day").fetchone()[0],
           store.get_meta(conn, "sector_map_at"), store.get_meta(conn, "sector_members_at"), store.get_meta(conn, "sector_fpi_at"),
           conn.execute("SELECT MAX(date) FROM index_hist").fetchone()[0])
    sig = str(sig)
    with _lock:
        if _cache.get("sig") == sig:
            return _cache["v"]
    L = _load(conn)
    if not L or not L["stocks"]:
        return dict(empty=True)
    groups = _groups(L)
    n500 = [s for s in L["stocks"] if s in L["R"].columns]
    T_all = L["T"][n500].sum(axis=1).replace(0, np.nan)
    if src.BENCH in L["IX"].columns and L["IX"][src.BENCH].notna().sum() > 300:
        bench_lv = L["IX"][src.BENCH]
        bench_r = bench_lv.pct_change()
    else:                                                                   # no index history yet: the cap-weighted Nifty 500 from its members
        w = pd.Series({s: (L["stocks"][s]["weight"] or 0.01) for s in n500})
        bench_r = (L["R"][n500] * w).sum(axis=1) / (L["R"][n500].notna() * w).sum(axis=1)
        bench_lv = (1 + bench_r.fillna(0)).cumprod()
    rows = [_group(L, g, bench_r, bench_lv, T_all) for g in groups]
    _rank(rows)
    _persistence(rows, bench_lv)
    fpi = _fpi(L, groups)
    for r, g in zip(rows, groups):
        r["fpi"] = (fpi.get("by") or {}).get(src.norm_sector(r["name"])) if r["kind"] == "industry" else None
        r["val"] = _valuation(L, r["name"]) if r["kind"] == "index" else None
        r["read"] = _read(r)
        r["members"] = _members(L, g, r)
        r.pop("_level", None), r.pop("_cw", None)

    # ---- the market behind the sectors
    P = L["P"][n500]
    last = P.iloc[-1]
    a = lambda n: _f(100 * (last > P.rolling(n, min_periods=int(n * 0.8)).mean().iloc[-1]).sum() / last.notna().sum(), 0)  # noqa: E731
    market = dict(ret={k: _f(_ret(bench_r, n)) for k, n in WINDOWS.items()}, a20=a(20), a50=a(50), a200=a(200), up=int((L["R"][n500].iloc[-1] > 0).sum()),
                  down=int((L["R"][n500].iloc[-1] < 0).sum()), hi=int((last >= P.rolling(252, min_periods=120).max().iloc[-1] * 0.999).sum()),
                  lo=int((last <= P.rolling(252, min_periods=120).min().iloc[-1] * 1.001).sum()), n=len(n500),
                  above200=bool(bench_lv.iloc[-1] > bench_lv.rolling(200).mean().iloc[-1]) if bench_lv.notna().sum() > 200 else None)

    # ---- the feed to the futures tab: where a stock's flow score sits inside a strong sector, and where it stands alone
    home: dict[str, dict] = {}
    for r in rows:
        for m in r["members"]:
            if m["score"] is None:
                continue
            h = home.setdefault(m["symbol"], dict(m, sectors=[]))
            h["sectors"].append(dict(key=r["key"], name=r["name"], kind=r["kind"], rank=r["rank"].get("m1"), of=r["of"], a50=r["breadth"].get("a50"), rs=r["rs"]["m1"]))
    feed = dict(with_=[], alone=[], weak=[])
    for h in home.values():
        ind = next((x for x in h["sectors"] if x["kind"] == "industry"), None) or h["sectors"][0]
        best = min(h["sectors"], key=lambda x: (x["rank"] or 99) / (x["of"] or 1))
        h["home"], h["best"] = ind, best
        strong = lambda x: x["rank"] and x["rank"] <= max(1, x["of"] // 3) and (x["a50"] or 0) >= 55  # noqa: E731
        weak = lambda x: x["rank"] and x["rank"] > x["of"] - max(1, x["of"] // 3)  # noqa: E731
        if h["score"] >= 3 and any(strong(x) for x in h["sectors"]):
            feed["with_"].append(h)
        elif h["score"] >= 3 and weak(ind):
            feed["alone"].append(h)
        elif h["score"] <= -3 and weak(ind):
            feed["weak"].append(h)
    for k in feed:
        feed[k].sort(key=lambda h: (-abs(h["score"]), -(h["ret"]["m1"] or 0)))

    v = dict(empty=False, last=L["last"], score_date=L["score_date"], rows=rows, industries=[r for r in rows if r["kind"] == "industry"],
             indices=[r for r in rows if r["kind"] == "index"], by_key={r["key"]: r for r in rows}, market=market, fpi=fpi, feed=feed, n_stocks=len(n500),
             sessions=len(L["dates"]), first=L["dates"][0], bench=src.BENCH)
    with _lock:
        _cache.update(sig=sig, v=v)
    return v


def forget() -> None:
    with _lock:
        _cache.clear()
