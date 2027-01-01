"""Sector rotation: the runs each sector makes against the Nifty 500, where each sector is in its run today, and what the back-tests say.

Recomputed by the daily pull (pull.py) whenever a new session, index history or NSDL file has arrived, and kept as one JSON document in `meta`.

A run: the relative line (sector / Nifty 500) rising until it falls TH from its peak, or falling until it rises TH from its low. Peaks and lows
are known only afterwards, so the run statistics describe; the triggers are what could be seen on the day.
A trigger is scored by a race started the next session: does the relative line gain BAR before it loses BAR? An entry trigger "held" if gaining
first beat the sector's every-day rate by MARGIN points in both halves of its history (to 2019, from 2020); an exit trigger likewise for losing first,
counted only while the sector is still ahead over three months.
Series: a sector index uses its own closes (from 2012). An NSE industry borrows the nearest sector index where there is one (IND_INDEX), else it is
today's members at today's weights from Nov 2022, too short for triggers.
"""
from __future__ import annotations

import json
import logging
import threading

import numpy as np
import pandas as pd

from app.futures import sector_calc, sector_src as src, store

logger = logging.getLogger(__name__)

TH, BAR, HORIZON, SPLIT, MARGIN = 0.08, 0.08, 250, "2020-01-01", 5
LONG_FROM = "2014-06-30"       # a series must start by here for its two halves to mean anything
START_MAX, TURN_OFF, FADE_OFF = 40, 2.5, 5.0
COST = 0.3
POOL = ["Nifty " + s for s in ("Auto", "Bank", "PSU Bank", "Financial Services Ex-Bank", "IT", "Pharma", "FMCG", "Metal", "Oil & Gas", "Power", "Realty",
                               "Cement", "Chemicals", "Capital Goods", "Consumer Durables", "Media", "Telecommunications")]
IND_INDEX = {"Automobile and Auto Components": "Nifty Auto", "Capital Goods": "Nifty Capital Goods", "Chemicals": "Nifty Chemicals",
             "Construction Materials": "Nifty Cement", "Consumer Durables": "Nifty Consumer Durables", "Fast Moving Consumer Goods": "Nifty FMCG",
             "Financial Services": "Nifty Bank", "Healthcare": "Nifty Healthcare Index", "Information Technology": "Nifty IT",
             "Media Entertainment & Publication": "Nifty Media", "Metals & Mining": "Nifty Metal", "Oil Gas & Consumable Fuels": "Nifty Oil & Gas",
             "Power": "Nifty Power", "Realty": "Nifty Realty", "Telecommunication": "Nifty Telecommunications"}
FPI_OF = {"Nifty Auto": "Automobile and Auto Components", "Nifty Bank": "Financial Services", "Nifty PSU Bank": "Financial Services",
          "Nifty Financial Services Ex-Bank": "Financial Services", "Nifty IT": "Information Technology", "Nifty Pharma": "Healthcare",
          "Nifty FMCG": "Fast Moving Consumer Goods", "Nifty Metal": "Metals & Mining", "Nifty Oil & Gas": "Oil, Gas & Consumable Fuels", "Nifty Power": "Power",
          "Nifty Realty": "Realty", "Nifty Cement": "Construction Materials", "Nifty Chemicals": "Chemicals", "Nifty Capital Goods": "Capital Goods",
          "Nifty Consumer Durables": "Consumer Durables", "Nifty Media": "Media, Entertainment & Publication", "Nifty Telecommunications": "Telecommunication"}
ENTRY = [("zz", 3), ("zz", 4), ("zz", 5), ("zz", 6), ("zz", 8), ("hi", 40), ("hi", 63), ("hi", 126), ("ma", 20), ("ma", 50), ("ma", 100), ("r21", 5), ("r21own", 3), ("deep", 5)]
EXIT = [("zz", 3), ("zz", 4), ("zz", 5), ("zz", 6), ("zz", 8), ("lo", 20), ("lo", 40), ("ma", 20), ("ma", 50), ("r21", 5)]
SPAN = {20: "20-day", 40: "40-day", 50: "50-day", 63: "3-month", 100: "100-day", 126: "6-month"}

_lock = threading.Lock()
_cache: dict = {}


def label(side: str, kind: str, p: int) -> str:
    if side == "in":
        return {"zz": f"{p}% off its low against the market", "hi": f"New {SPAN.get(p, p)} high against the market", "ma": f"Above its rising {SPAN.get(p, p)} average against the market",
                "r21": f"{p}% ahead of the market over a month", "r21own": f"{p}% ahead over a month, sector above its own 50-day average",
                "deep": f"{p}% off its low after lagging 10% in six months"}[kind]
    return {"zz": f"{p}% off its peak against the market", "lo": f"New {SPAN.get(p, p)} low against the market", "ma": f"Below its {SPAN.get(p, p)} average against the market",
            "r21": f"{p}% behind the market over a month"}[kind]


# ---------------------------------------------------------------------------------------------------------------- the arithmetic
def _race(v: np.ndarray) -> np.ndarray:
    """+1 where v gains BAR before losing it, -1 the other way, 0 where neither happens inside HORIZON sessions."""
    n = len(v)
    o = np.zeros(n, dtype=int)
    for i in range(n):
        up, dn = v[i] * (1 + BAR), v[i] * (1 - BAR)
        for j in range(i + 1, min(n, i + HORIZON)):
            if v[j] >= up:
                o[i] = 1
                break
            if v[j] <= dn:
                o[i] = -1
                break
    return o


def _legs(v: np.ndarray, th: float) -> list[dict]:
    """Runs of v: d (+1 up, -1 down), a (start), z (peak or low), c (the day the run could first be seen), x (the day its end could; None while open)."""
    res, lo, hi, d, start, conf = [], 0, 0, 0, 0, None
    for i in range(1, len(v)):
        if d == 0:
            if v[i] > v[hi]:
                hi = i
            if v[i] < v[lo]:
                lo = i
            if v[i] >= v[lo] * (1 + th):
                d, start, hi, conf = 1, lo, i, i
            elif v[i] <= v[hi] * (1 - th):
                d, start, lo, conf = -1, hi, i, i
        elif d == 1:
            if v[i] > v[hi]:
                hi = i
            elif v[i] <= v[hi] * (1 - th):
                res.append(dict(d=1, a=start, z=hi, c=conf, x=i))
                d, start, lo, conf = -1, hi, i, i
        else:
            if v[i] < v[lo]:
                lo = i
            elif v[i] >= v[lo] * (1 + th):
                res.append(dict(d=-1, a=start, z=lo, c=conf, x=i))
                d, start, hi, conf = 1, lo, i, i
    if d:
        res.append(dict(d=d, a=start, z=hi if d == 1 else lo, c=conf, x=None))
    return res


def _first(cond: pd.Series, gap: int = 10) -> list[int]:
    c = cond.fillna(False).values
    res, last = [], -10 ** 6
    for i in range(1, len(c)):
        if c[i]:
            if i - last > gap:
                res.append(i)
            last = i
    return res


def _events(side: str, kind: str, p: int, rel: pd.Series, own: pd.Series) -> list[int]:
    v = rel.values
    if kind in ("zz", "deep"):
        L = _legs(v, p / 100)
        idx = [l["c"] for l in L if l["d"] == (1 if side == "in" else -1) and l["c"] is not None]
        if kind == "deep":
            lag = ((rel / rel.shift(126) - 1).rolling(30).min() < -0.10).values
            idx = [i for i in idx if lag[i]]
        return idx
    if kind == "hi":
        return _first(rel >= rel.rolling(p).max())
    if kind == "lo":
        return _first(rel <= rel.rolling(p).min())
    if kind == "ma":
        m = rel.rolling(p).mean()
        return _first((rel > m) & (m > m.shift(10))) if side == "in" else _first(rel < m)
    r21 = rel / rel.shift(21) - 1
    if kind == "r21":
        return _first(r21 > p / 100) if side == "in" else _first(r21 < -p / 100)
    return _first((r21 > p / 100) & (own > own.rolling(50).mean()))          # r21own


def _status(side: str, kind: str, p: int, rel: pd.Series, own: pd.Series, run: dict | None) -> dict:
    """Where the trigger stands today: a sentence, whether its condition is true, and how far along it is (0 to 1) where that can be measured."""
    last = float(rel.iloc[-1])
    f = lambda x: f"{abs(x):.1f}%"  # noqa: E731
    if kind in ("zz", "deep"):
        if side == "in":
            off = run["off"] if run and run["dir"] == "down" else None
            if off is None:
                return dict(text="Already in a run", hit=True, prog=1.0)
            return dict(text=f"{f(off)} off its low, trigger at {p}%", hit=off >= p, prog=round(min(1.0, max(0.0, off / p)), 2))
        off = -run["off"] if run and run["dir"] == "up" else None
        if off is None:
            return dict(text="Not in a run", hit=False, prog=None)
        return dict(text=f"{f(off)} off its peak, exit at {p}%", hit=off >= p, prog=round(min(1.0, max(0.0, off / p)), 2))
    if kind == "hi":
        gap = (last / float(rel.rolling(p).max().iloc[-1]) - 1) * 100
        return dict(text=f"At a {SPAN.get(p, p)} high today" if gap > -0.05 else f"{f(gap)} below its {SPAN.get(p, p)} high", hit=gap > -0.05, prog=None)
    if kind == "lo":
        gap = (last / float(rel.rolling(p).min().iloc[-1]) - 1) * 100
        return dict(text=f"At a {SPAN.get(p, p)} low today" if gap < 0.05 else f"{f(gap)} above its {SPAN.get(p, p)} low", hit=gap < 0.05, prog=None)
    if kind == "ma":
        m = rel.rolling(p).mean()
        gap = (last / float(m.iloc[-1]) - 1) * 100
        rising = bool(m.iloc[-1] > m.iloc[-11]) if len(m) > 11 else False
        if side == "in":
            hit = gap > 0 and rising
            return dict(text=(f"Above its {SPAN.get(p, p)} average, which is {'rising' if rising else 'still falling'}" if gap > 0 else f"{f(gap)} below its {SPAN.get(p, p)} average"), hit=hit, prog=None)
        return dict(text=f"Below its {SPAN.get(p, p)} average today" if gap < 0 else f"{f(gap)} above its {SPAN.get(p, p)} average", hit=gap < 0, prog=None)
    r21 = (last / float(rel.iloc[-22]) - 1) * 100 if len(rel) > 22 else 0.0
    if side == "in":
        ok = r21 > p and (kind == "r21" or bool(own.iloc[-1] > own.rolling(50).mean().iloc[-1]))
        return dict(text=f"{r21:+.1f}% against the market over a month, trigger at +{p}%", hit=ok, prog=round(min(1.0, max(0.0, r21 / p)), 2))
    return dict(text=f"{r21:+.1f}% against the market over a month, exit at −{p}%", hit=r21 < -p, prog=round(min(1.0, max(0.0, -r21 / p)), 2))


def _rate(idx, o, dates, want, lo=None, hi=None) -> tuple[int, int]:
    k = [i + 1 for i in idx if i + 1 < len(o) and (lo is None or dates[i] >= lo) and (hi is None or dates[i] < hi)]
    r = o[k] if k else np.array([], dtype=int)
    r = r[r != 0]
    return int((r == want).sum()), int(len(r))


def _pct(a, b):
    return round(100 * a / b) if b else None


def _q(a, p, nd=1):
    a = [x for x in a if x is not None]
    return round(float(np.percentile(a, p)), nd) if a else None


# ---------------------------------------------------------------------------------------------------------------- one series
def _analyse(name: str, s: pd.Series, bench: pd.Series) -> dict:
    """Everything about one relative line: its runs, where it is today, each trigger's record and standing."""
    b = bench.reindex(s.index)
    rel = (s / b).dropna()
    own, b = s.reindex(rel.index), b.reindex(rel.index)
    v, dates, n = rel.values, list(rel.index), len(rel)
    L = _legs(v, TH)
    yrs = max(n / 250.0, 0.1)
    is_long = dates[0] <= LONG_FROM
    ups, downs = [], []
    for k, l in enumerate(L):
        if l["x"] is None:
            continue
        rec = dict(start=dates[l["a"]], end=dates[l["z"]], size=round((v[l["z"]] / v[l["a"]] - 1) * 100, 1), days=l["z"] - l["a"],
                   own=round((own.iloc[l["z"]] / own.iloc[l["a"]] - 1) * 100, 1), mkt=round((b.iloc[l["z"]] / b.iloc[l["a"]] - 1) * 100, 1))
        if l["d"] == 1:
            nx = L[k + 1] if k + 1 < len(L) else None
            if nx:
                rec["back"] = round((v[nx["z"]] / v[nx["a"]] - 1) * 100, 1)
                rec["back_days"] = nx["z"] - nx["a"]
                rec["back_own"] = round((own.iloc[nx["z"]] / own.iloc[nx["a"]] - 1) * 100, 1)
                rec["retrace"] = round((v[l["z"]] - v[nx["z"]]) / (v[l["z"]] - v[l["a"]]) * 100)
                rec["back_open"] = nx["x"] is None
            ups.append(rec)
        else:
            downs.append(rec)
    typ = dict(n=len(ups), per_year=round(len(ups) / yrs, 1), size=_q([r["size"] for r in ups], 50), days=_q([r["days"] for r in ups], 50, 0),
               own=_q([r["own"] for r in ups], 50), retrace=_q([r["retrace"] for r in ups if "retrace" in r and not r.get("back_open")], 50, 0),
               dn_size=_q([r["size"] for r in downs], 50), dn_days=_q([r["days"] for r in downs], 50, 0), years=round(yrs, 1), first=dates[0])

    run = None
    if L and L[-1]["x"] is None:
        l = L[-1]
        up = l["d"] == 1
        run = dict(dir="up" if up else "down", since=dates[l["a"]], days=n - 1 - l["a"], seen=dates[l["c"]], now=round((v[-1] / v[l["a"]] - 1) * 100, 1),
                   size=round((v[l["z"]] / v[l["a"]] - 1) * 100, 1), off=round((v[-1] / v[l["z"]] - 1) * 100, 1), extreme=dates[l["z"]], at_extreme=l["z"] == n - 1,
                   own=round((own.iloc[-1] / own.iloc[l["a"]] - 1) * 100, 1), mkt=round((b.iloc[-1] / b.iloc[l["a"]] - 1) * 100, 1))
        if up:
            run["phase"] = "starting" if run["days"] <= START_MAX else "leading"
            run["fading"] = run["off"] <= -FADE_OFF
            run["end_at"] = round((TH * 100) + run["off"], 1)       # points left before the run counts as over
        else:
            run["phase"] = "turning" if run["off"] >= TURN_OFF else "falling"
            run["end_at"] = round(TH * 100 - run["off"], 1)

    # the line for the drawing: from a little before the run began (or the last 300 sessions), rebased to 100 at the run's start
    a0 = L[-1]["a"] if L else max(0, n - 250)
    i0 = max(0, min(a0 - 20, n - 60), n - 420)
    seg = rel.iloc[i0:]
    base = float(v[a0]) if a0 >= i0 else float(seg.iloc[0])
    step = max(1, len(seg) // 150)
    pick = sorted(set(list(range(0, len(seg), step)) + [len(seg) - 1] + ([L[-1]["z"] - i0] if L and L[-1]["z"] >= i0 else []) + ([a0 - i0] if a0 >= i0 else [])))
    line = dict(pts=[[seg.index[i], round(float(seg.iloc[i]) / base * 100, 2)] for i in pick], start=dates[a0] if a0 >= i0 else None,
                extreme=round(float(v[L[-1]["z"]]) / base * 100, 2) if L else None)

    out = dict(source=name, long=is_long, typ=typ, run=run, line=line, runs=sorted(ups, key=lambda r: -r["size"])[:6], last=dates[-1], entry=None, exit=None,
               tested=[], why=None)
    internals = dict(rel=rel, own=own, dates=dates, L=L, ups=ups, downs=downs)
    if not is_long:
        out["why"] = "short"
        return dict(out, _i=internals)
    o = _race(v)
    lead = (rel >= rel.shift(63)).values
    res = o[o != 0]
    lres = o[lead]
    lres = lres[lres != 0]
    base_in, base_out = _pct((res == 1).sum(), len(res)), _pct((lres == -1).sum(), len(lres))
    E = {(k, p): _events("in", k, p, rel, own) for k, p in ENTRY}
    X = {(k, p): _events("out", k, p, rel, own) for k, p in EXIT}
    best = {"in": None, "out": None}
    for side, T, want, base in (("in", E, 1, base_in), ("out", X, -1, base_out)):
        for (k, p), idx in T.items():
            if side == "out":
                idx = [i for i in idx if lead[i]]
            a, t = _rate(idx, o, dates, want)
            a1, t1 = _rate(idx, o, dates, want, hi=SPLIT)
            a2, t2 = _rate(idx, o, dates, want, lo=SPLIT)
            row = dict(side=side, kind=k, p=p, label=label(side, k, p), n=t, rate=_pct(a, t), n1=t1, h1=_pct(a1, t1), n2=t2, h2=_pct(a2, t2), base=base, held=False)
            if t1 >= 5 and t2 >= 5 and base is not None and row["h1"] >= base + MARGIN and row["h2"] >= base + MARGIN:
                row["held"] = True
                row["edge"] = min(row["h1"], row["h2"]) - base
                row["thin"] = t < 25
                if best[side] is None or row["edge"] > best[side]["edge"]:
                    best[side] = row
            out["tested"].append(row)
    for side, key in (("in", "entry"), ("out", "exit")):
        if best[side]:
            t = dict(best[side])
            t["status"] = _status(side, t["kind"], t["p"], rel, own, run)
            out[key] = t
    out["base_in"], out["base_out"] = base_in, base_out
    if out["exit"] and out["exit"]["kind"] == "zz" and run and run["dir"] == "up" and line["extreme"]:
        line["exit_at"] = round(line["extreme"] * (1 - out["exit"]["p"] / 100), 2)
    return dict(out, _i=dict(internals, o=o, lead=lead, E=E, X=X))


# ---------------------------------------------------------------------------------------------------------------- the cards
def _trade(i: dict, ent: list[int], ext: list[int], lo=None, hi=None) -> list[float]:
    rel, dates, e, x, pos, out = i["rel"].values, i["dates"], set(ent), set(ext), None, []
    for k in range(len(rel) - 1):
        if pos is None and k in e:
            pos = k + 1
        elif pos is not None and k in x and k + 1 > pos:
            if (lo is None or dates[pos] >= lo) and (hi is None or dates[pos] < hi):
                out.append((rel[k + 1] / rel[pos] - 1) * 100 - COST)
            pos = None
    return out


def _cards(D: dict[str, dict], h: pd.DataFrame, bench: pd.Series, pool_names: list[str] | None = None) -> dict:
    pool_names = pool_names or POOL
    pool = [D[n] for n in pool_names if n in D and D[n].get("_i") and "o" in D[n]["_i"]]
    if len(pool) < 8:
        return {}
    ups = [r for d in pool for r in d["_i"]["ups"]]
    yrs = sum(d["typ"]["years"] for d in pool)
    sz, dy = [r["size"] for r in ups], [r["days"] for r in ups]
    done = [r for r in ups if "back" in r and not r.get("back_open")]
    rt = [r["retrace"] for r in done]
    own50, bown50 = _q([r["own"] for r in ups], 50), _q([r["back_own"] for r in done], 50)
    peak = 100000 * (1 + own50 / 100)
    runs = dict(n=len(ups), sectors=len(pool), per_sector_year=round(len(ups) / yrs, 2), per_month=round(len(ups) / yrs * len(pool) / 12, 1),
                size50=_q(sz, 50), size75=_q(sz, 75), size90=_q(sz, 90), days50=_q(dy, 50, 0), own50=own50, mkt50=_q([r["mkt"] for r in ups], 50),
                back50=_q([r["back"] for r in done], 50), back_days50=_q([r["back_days"] for r in done], 50, 0), back_own50=bown50,
                full=_pct(sum(x >= 100 for x in rt), len(rt)), own_fell=_pct(sum(r["back_own"] < 0 for r in done), len(done)),
                peak=round(peak, -2), after=round(peak * (1 + bown50 / 100), -2), first=min(d["typ"]["first"] for d in pool))

    def pooled(kind, specs, want):
        rows = []
        for k, p in specs:
            a = t = a1 = t1 = a2 = t2 = 0
            for d in pool:
                i = d["_i"]
                idx = i[kind][(k, p)]
                if kind == "X":
                    idx = [j for j in idx if i["lead"][j]]
                x, y = _rate(idx, i["o"], i["dates"], want); a += x; t += y
                x, y = _rate(idx, i["o"], i["dates"], want, hi=SPLIT); a1 += x; t1 += y
                x, y = _rate(idx, i["o"], i["dates"], want, lo=SPLIT); a2 += x; t2 += y
            rows.append(dict(kind=k, p=p, label=label("in" if kind == "E" else "out", k, p), n=t, rate=_pct(a, t), h1=_pct(a1, t1), h2=_pct(a2, t2)))
        return rows

    def base(want, lead_only):
        a = t = 0
        for d in pool:
            o = d["_i"]["o"][d["_i"]["lead"]] if lead_only else d["_i"]["o"]
            o = o[o != 0]; a += int((o == want).sum()); t += len(o)
        return _pct(a, t)

    ent, ext = pooled("E", ENTRY, 1), pooled("X", EXIT, -1)
    bi, bo = base(1, False), base(-1, True)
    for rows, b in ((ent, bi), (ext, bo)):
        for r in rows:
            r["held"] = r["h1"] is not None and r["h2"] is not None and r["h1"] >= b + 3 and r["h2"] >= b + 3
    t1 = [x for d in pool for x in _trade(d["_i"], d["_i"]["E"][("hi", 126)], d["_i"]["X"][("zz", 8)], hi=SPLIT)]
    t2 = [x for d in pool for x in _trade(d["_i"], d["_i"]["E"][("hi", 126)], d["_i"]["X"][("zz", 8)], lo=SPLIT)]
    rule = dict(n1=len(t1), avg1=round(float(np.mean(t1)), 1) if t1 else None, n2=len(t2), avg2=round(float(np.mean(t2)), 1) if t2 else None,
                win=_pct(sum(x > 0 for x in t1 + t2), len(t1 + t2)))

    names = [n for n in pool_names if n in h.columns]
    r63 = (h[names] / h[names].shift(63) - 1).sub(bench / bench.shift(63) - 1, axis=0).dropna(how="all")
    wk = r63.iloc[::5]
    rk = wk.rank(axis=1, ascending=False)
    top = rk <= 3
    first = rk.idxmin(axis=1)
    changes = int((first != first.shift()).sum() - 1)
    stay = lambda w: _pct(float((top & top.shift(-w)).sum().sum()), float(top.iloc[:-w].sum().sum()))  # noqa: E731
    lead = dict(changes_per_year=round(changes / (len(wk) * 5 / 250), 0), weeks_between=round(52 / max(changes / (len(wk) * 5 / 250), 0.1), 1),
                stay_1m=stay(4), stay_3m=stay(13), chance=_pct(3, len(names)), no1=first.iloc[-1], top3=list(rk.iloc[-1].nsmallest(3).index))
    return dict(runs=runs, entry=dict(base=bi, rows=ent), exit=dict(base=bo, rows=ext), rule=rule, lead=lead)


def _money(conn, D: dict[str, dict]) -> dict:
    """Do the money readings improve an entry trigger or warn of an end? Members and weights are today's, history from Nov 2022."""
    eq = pd.read_sql_query("SELECT symbol, date, prev_close, close, vwap, volume, delivered FROM eq_hist", conn)
    if eq.empty:
        return {}
    eq["ret"] = (eq["close"] / eq["prev_close"] - 1).where(eq["prev_close"] > 0).clip(-0.4, 0.4)
    eq["turn"] = eq["vwap"].fillna(eq["close"]) * eq["volume"]
    R = eq.pivot(index="date", columns="symbol", values="ret").sort_index()
    T = eq.pivot(index="date", columns="symbol", values="turn").reindex(R.index)
    Dl = eq.pivot(index="date", columns="symbol", values="delivered").reindex(R.index)
    P = (1 + R.fillna(0)).cumprod().where(R.notna())
    fh = pd.read_sql_query("SELECT symbol, date, prev_close, close, oi_all, d_oi FROM hist_day", conn)
    fh["flow"] = (fh["d_oi"] * fh["close"]).abs() * np.sign(fh["close"] - fh["prev_close"])
    fh["oiv"] = fh["oi_all"] * fh["close"]
    FL = fh.pivot(index="date", columns="symbol", values="flow").reindex(R.index)
    OV = fh.pivot(index="date", columns="symbol", values="oiv").reindex(R.index)
    mem: dict[str, list[str]] = {}
    for r in conn.execute("SELECT index_name, symbol FROM index_member"):
        mem.setdefault(r[0], []).append(r[1])
    fpi = pd.read_sql_query("SELECT sector, published, equity_net, equity_auc FROM fpi_sector WHERE published IS NOT NULL", conn)
    above20 = (P > P.rolling(20).mean()).where(P.notna())
    d10 = Dl.rolling(10).sum()
    heavy = (d10 > 1.5 * d10.shift(10).rolling(60).median()).where(d10.notna())
    tot = T.sum(axis=1)
    start = R.index[min(70, len(R.index) - 1)]
    ev_in, ev_out, days = [], [], []
    for nm in POOL:
        d = D.get(nm)
        m = [s for s in mem.get(nm, []) if s in P.columns]
        if not d or "o" not in d.get("_i", {}) or len(m) < 3:
            continue
        i = d["_i"]
        fm = [s for s in m if s in FL.columns]
        M = pd.DataFrame(index=R.index)
        M["b20"] = above20[m].mean(axis=1) * 100
        share = (T[m].sum(axis=1) / tot).rolling(10).mean()
        M["turn_x"] = share / share.shift(10).rolling(60).median()
        M["heavy"] = heavy[m].mean(axis=1) * 100
        M["fut"] = FL[fm].sum(axis=1).rolling(10).sum() / OV[fm].sum(axis=1).shift(10) * 100 if fm else np.nan
        f = fpi[fpi["sector"] == FPI_OF.get(nm)].sort_values("published")
        f = f.assign(pct=f["equity_net"] / f["equity_auc"] * 100).drop_duplicates("published").set_index("published")
        M["fpi"] = f["pct"].reindex(R.index, method="ffill") if len(f) else np.nan
        M = M.reindex(i["dates"])
        o, dates = i["o"], i["dates"]
        for k, p in (("zz", 5), ("zz", 4), ("ma", 20), ("hi", 40)):
            for j in i["E"][(k, p)]:
                if dates[j] >= start and j + 1 < len(o) and o[j + 1] != 0:
                    ev_in.append(dict(trigger=label("in", k, p), win=bool(o[j + 1] == 1), **M.iloc[j].to_dict()))
        ok = np.array([x >= start for x in dates]) & i["lead"]
        oo = pd.Series(o, index=dates).shift(-1)
        days.append(pd.DataFrame(dict(o=oo[ok])))
        W = {"Futures flow turns negative": _first(M["fut"] < 0), "Under 40% of stocks above their 20-day average": _first(M["b20"] < 40),
             "Turnover share cools below 0.9x": _first(M["turn_x"] < 0.9), "Heavy delivery fades below 10% of stocks": _first(M["heavy"] < 10),
             "FPI fortnight turns to selling": _first(M["fpi"] < 0, gap=3)}
        for wn, idx in W.items():
            for j in idx:
                if ok[j] and j + 1 < len(o) and o[j + 1] != 0:
                    ev_out.append(dict(warn=wn, loss=bool(o[j + 1] == -1)))
    if not ev_in:
        return {}
    I, O, Dd = pd.DataFrame(ev_in), pd.DataFrame(ev_out), pd.concat(days)
    Dd = Dd[Dd["o"].notna() & (Dd["o"] != 0)]
    cuts = [("heavy", 20, "Heavy delivery in over 1 in 5 stocks"), ("b20", 60, "Over 60% of stocks above their 20-day average"), ("turn_x", 1.1, "Turnover share above 1.1x usual"),
            ("fut", 0, "Futures net flow positive"), ("fpi", 0, "FPIs bought in the last fortnight")]
    rows = []
    for k, th, lab in cuts:
        lifts, n = [], 0
        for _, g in I.groupby("trigger"):
            a, b = g[g[k] > th], g[g[k] <= th]
            if len(a) >= 15 and len(b) >= 15:
                lifts.append(_pct(a["win"].sum(), len(a)) - _pct(b["win"].sum(), len(b)))
                n += len(a)
        if lifts:
            rows.append(dict(reading=lab, lo=min(lifts), hi=max(lifts), n=n, helps=min(lifts) >= 3))
    warn = [dict(warn=w, n=len(g), rate=_pct(g["loss"].sum(), len(g))) for w, g in O.groupby("warn")] if len(O) else []
    return dict(since=start, n=len(I), entry=rows, base_out=_pct(int((Dd["o"] == -1).sum()), len(Dd)), warn=warn)


def _fpi_runs(conn) -> dict:
    f = pd.read_sql_query("SELECT sector, period_end, equity_net, equity_auc FROM fpi_sector", conn)
    f = f[~f["sector"].isin({"Grand Total", "Others", "Sovereign", "Forest Materials", "Diversified", "Utilities"})]
    if f.empty:
        return {}
    net = f.pivot_table(index="period_end", columns="sector", values="equity_net", aggfunc="last").sort_index()
    auc = f.pivot_table(index="period_end", columns="sector", values="equity_auc", aggfunc="last").sort_index()
    runs = []
    for s in net.columns:
        v = net[s].dropna()
        a = auc[s].reindex(v.index)
        sign = np.sign(v.values)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and sign[j + 1] == sign[i]:
                j += 1
            b = a.iloc[i - 1] if i > 0 else a.iloc[i]
            runs.append(dict(sector=s, dir=int(sign[i]), n=j - i + 1, cr=float(v.iloc[i:j + 1].sum()), pct=float(v.iloc[i:j + 1].sum() / b * 100) if b else None, open=j == len(v) - 1))
            i = j + 1
    Rn = pd.DataFrame(runs)
    buy = Rn[(Rn["dir"] == 1) & ~Rn["open"]]
    if buy.empty:
        return {}
    pairs = [(a["n"], -b["cr"] / a["cr"] * 100) for a, b in zip(runs, runs[1:]) if a["sector"] == b["sector"] and a["dir"] == 1 and b["dir"] == -1 and not b["open"] and a["cr"] > 0]
    big = [x for n, x in pairs if n >= 3]
    yrs = len(net) / 24
    return dict(fortnights=len(net), sectors=len(net.columns), from_=net.index[0], per_sector_year=round(len(buy) / len(net.columns) / yrs, 1), len50=_q(buy["n"], 50, 0),
                one=_pct(int((buy["n"] == 1).sum()), len(buy)), three=_pct(int((buy["n"] >= 3).sum()), len(buy)), cr50=_q(buy["cr"], 50, 0),
                pct50=_q(buy["pct"].dropna(), 50, 1), cr50_3=_q(buy[buy["n"] >= 3]["cr"], 50, 0), leaves50=_q([x for _, x in pairs], 50, 0), leaves50_3=_q(big, 50, 0), n_3=len(big))


# ---------------------------------------------------------------------------------------------------------------- everything
def compute(conn) -> dict:
    ih = pd.read_sql_query("SELECT name, date, close FROM index_hist", conn)
    if ih.empty or src.BENCH not in set(ih["name"]):
        return {}
    h = ih.pivot(index="date", columns="name", values="close").sort_index()
    bench = h[src.BENCH].dropna()
    stocks = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT symbol, industry, weight FROM sector_stock")}
    D: dict[str, dict] = {}

    def by_index(name):
        if name not in D:
            D[name] = _analyse(name, h[name].dropna(), bench)
        return D[name]

    groups: dict[str, dict] = {}
    for name in src.LAYER_NAMES:
        if name in h.columns and h[name].notna().sum() > 300:
            groups[sector_calc.slug(name)] = dict(by_index(name), name=name, borrowed=False)
    inds = sorted({v[0] for v in stocks.values() if v[0]})
    own_needed = [n for n in inds if IND_INDEX.get(n) not in h.columns]
    R = None
    if own_needed:
        eq = pd.read_sql_query("SELECT symbol, date, prev_close, close FROM eq_hist", conn)
        eq["ret"] = (eq["close"] / eq["prev_close"] - 1).where(eq["prev_close"] > 0).clip(-0.4, 0.4)
        R = eq.pivot(index="date", columns="symbol", values="ret").sort_index()
    for name in inds:
        ix = IND_INDEX.get(name)
        if ix in h.columns and h[ix].notna().sum() > 300:
            groups[sector_calc.slug(name)] = dict(by_index(ix), name=name, borrowed=True)
            continue
        m = [s for s, v in stocks.items() if v[0] == name and s in R.columns]
        if len(m) < 3:
            continue
        w = pd.Series({s: (stocks[s][1] or 0.01) for s in m})
        r = (R[m] * w).sum(axis=1) / (R[m].notna() * w).sum(axis=1).replace(0, np.nan)
        lvl = (1 + r.fillna(0)).cumprod()
        a = _analyse("its stocks at today's weights", lvl, bench)
        groups[sector_calc.slug(name)] = dict(a, name=name, borrowed=False, own=True)
    cards = _cards(D, h, bench)
    try:
        cards["money"] = _money(conn, D)
    except Exception as e:  # noqa: BLE001 - the money tests are an extra; the runs and triggers must still be stored
        logger.warning("sector_bt: money tests failed: %s", e)
        cards["money"] = {}
    try:
        cards["fpi"] = _fpi_runs(conn)
    except Exception as e:  # noqa: BLE001
        logger.warning("sector_bt: FPI runs failed: %s", e)
        cards["fpi"] = {}
    for g in groups.values():
        g.pop("_i", None)
    return dict(asof=h.index[-1], th=round(TH * 100), bar=round(BAR * 100), split=SPLIT, groups={k: {a: b for a, b in g.items() if a != "_i"} for k, g in groups.items()}, cards=cards)


def _js(o):
    """numpy scalars as plain JSON values (a numpy bool would otherwise be written as the string "False")."""
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return None if np.isnan(o) else float(o)
    return str(o)


def _sig(conn) -> str:
    return str((conn.execute("SELECT MAX(date) FROM index_hist").fetchone()[0], conn.execute("SELECT MAX(date), COUNT(*) FROM eq_hist").fetchone()[:],
                store.get_meta(conn, "sector_fpi_at"), store.get_meta(conn, "sector_members_at"), 2))


def refresh(conn, force: bool = False) -> bool:
    """Recompute and store if anything it reads has changed. Returns True when it recomputed."""
    sig = _sig(conn)
    if not force and store.get_meta(conn, "sector_bt_sig") == sig and store.get_meta(conn, "sector_bt"):
        return False
    v = compute(conn)
    if not v:
        return False
    v["computed"] = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M")
    store.set_meta(conn, "sector_bt", json.dumps(v, default=_js))
    store.set_meta(conn, "sector_bt_sig", sig)
    conn.commit()
    with _lock:
        _cache.clear()
    return True


def load(conn, ensure: bool = True) -> dict:
    """The stored document. With ensure, a stale or missing one is recomputed first (the pull normally does this)."""
    if ensure:
        try:
            refresh(conn)
        except Exception as e:  # noqa: BLE001 - show the last good document rather than fail the page
            logger.warning("sector_bt: refresh failed: %s", e)
    raw = store.get_meta(conn, "sector_bt")
    if not raw:
        return {}
    with _lock:
        if _cache.get("raw") is raw or _cache.get("len") == (len(raw), hash(raw)):
            return _cache["v"]
    v = json.loads(raw)
    with _lock:
        _cache.update(len=(len(raw), hash(raw)), v=v)
    return v
