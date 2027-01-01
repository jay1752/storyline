"""Every strategy over a grid of settings, saved per underlying, and what the page reads back from those files.

    python -m app.options.sweep --all [--jobs 6]      every underlying with stored chains
    python -m app.options.sweep NIFTY RELIANCE        only these

One file per underlying, OPTIONS_DATA/opt_sweep/SYMBOL.csv.gz: one row per (strategy, expiry, entry and exit days, deltas, stop, target, VIX rule,
IV-rank rule) with the result after costs. _summary.json beside them holds one line per underlying and strategy.

SYMBOL.trades.npz beside each file keeps every trade of every setting before the VIX and IV-rank rules (setting, entry session, result), so the
page can ask afterwards how each setting did in past sessions whose conditions matched today's (like(), below).

A test "held up" when it has enough trades (30 on weekly expiries, 12 on monthly), made money after costs over the whole history, and made money
in each half of it. With thousands of tests the best one is partly luck: the share of neighbouring settings that held up says more than the top row.
"""
import argparse
import itertools
import json
import sys
import time
from urllib.parse import urlencode
from datetime import datetime
from functools import lru_cache
from multiprocessing import Pool

import numpy as np
import pandas as pd

from app.options import data, engine
from app.options.engine import Params, STRATEGIES

DIR = data.ROOT / "opt_sweep"
SUMMARY = DIR / "_summary.json"
MIN_N = {"weekly": 30, "monthly": 12}
MIN_LIKE = {"weekly": 12, "monthly": 6}          # trades a setting needs inside the matching sessions before it is counted
SET_KEYS = ["strategy", "expiry_kind", "entry_dte", "exit_dte", "short_delta", "wing_delta", "stop_pct", "target_pct"]
KEYS = ["strategy", "expiry_kind", "entry_dte", "entry_last", "exit_dte", "short_delta", "wing_delta", "stop_pct", "target_pct", "vix_min", "vix_max", "ivr_min", "ivr_max"]
USES_SHORT, USES_WING = engine.USES_SHORT, engine.USES_WING
SHORTS, WINGS = (0.10, 0.16, 0.20, 0.25, 0.30), (0.05, 0.10)


def grid(index: bool) -> dict:
    """The settings tried. Stocks get a smaller grid: there are about 220 of them and each has one expiry a month."""
    if index:
        return dict(entry={"weekly": (7, 5, 3, 2), "monthly": (45, 30, 21, 14)}, last={"weekly": {7: 4, 5: 3, 3: 2}, "monthly": {45: 30, 30: 21, 21: 14}}, exit={"weekly": (0, 1), "monthly": (0, 7)},
                    credit=dict(stop=(0, 100, 200), target=(0, 50)), debit=dict(stop=(0, 50), target=(0, 50, 100)),
                    vix=((0, 0), (12, 0), (14, 0), (16, 0), (20, 0), (0, 14), (0, 16), (14, 20)), ivr=((0, 100), (50, 100), (0, 50)))
    return dict(entry={"monthly": (30, 21, 14)}, last={"monthly": {30: 21, 21: 14}}, exit={"monthly": (0, 7)},
                credit=dict(stop=(0, 100), target=(0, 50)), debit=dict(stop=(0, 50), target=(0, 100)),
                vix=((0, 0), (14, 0), (0, 14)), ivr=((0, 100), (50, 100), (0, 50)))


def _measure(pnl, entry, exit_, yr, mid, lot):
    n = len(pnl)
    eq = np.cumsum(pnl)
    dd = float((eq - np.maximum(np.maximum.accumulate(eq), 0)).min())
    wins = pnl[pnl > 0].sum()
    losses = pnl[pnl <= 0].sum()
    span = max((exit_.max() - entry.min()) / np.timedelta64(365, "D"), 0.25)
    first = entry < mid
    ys = np.unique(yr)
    pos = sum(1 for y in ys if pnl[yr == y].sum() > 0)
    total = float(eq[-1])
    return [n, round(100 * float((pnl > 0).mean()), 1), round(total, 2), round(total * lot), round(total * lot / span), round(total * lot / n),
            round(float(pnl.min()) * lot), round(dd * lot), round(float(wins / -losses), 2) if losses < 0 else None,
            round(float(pnl[first].sum()) * lot), round(float(pnl[~first].sum()) * lot), pos, len(ys)]


COLS = KEYS + ["n", "win", "total", "total_rs", "per_year_rs", "avg_rs", "worst_rs", "dd_rs", "pf", "h1_rs", "h2_rs", "yrs_pos", "yrs", "ok"]


ONLY: tuple = ()


def run(symbol: str) -> dict:
    """Run the grid for one underlying and save it. Returns its summary line. With ONLY set, just those strategies are run and they replace
    their rows in the saved file; the other strategies' rows are kept."""
    t0 = time.time()
    index = symbol in data.INDICES
    g = grid(index)
    memo: dict = {}
    rows = []
    sets, t_sid, t_day, t_pnl = [], [], [], []
    lot = sessions = None
    for kind, entries in g["entry"].items():
        for strat, (_, side) in STRATEGIES.items():
            if ONLY and strat not in ONLY:
                continue
            shorts = SHORTS if strat in USES_SHORT else (Params.short_delta,)
            wings = WINGS if strat in USES_WING else (Params.wing_delta,)
            ex = g[side]
            for dte, sd, wd in itertools.product(entries, shorts, wings):
                # last: the entry window's last day for this entry setting (0 = none). With one, every session of the window is a candidate
                # (engine.paths) and two sets of rows are written: entry on the window's first session only (entry_last 0), and entry on any
                # session of the window whose VIX and IV-rank conditions pass (entry_last = last): one trade an expiry, its result the average
                # over that expiry's entry days.
                last = g.get("last", {}).get(kind, {}).get(dte, 0)
                p = Params(symbol=symbol, strategy=strat, expiry_kind=kind, entry_dte=dte, entry_last=last, short_delta=sd, wing_delta=wd).clean()
                cand, lot, sessions = engine.paths(p, memo)
                lot_ = lot or 1
                for win in ((0, last) if last else (0,)):
                    found = cand if win else [x for x in cand if x["first"]]
                    if not found:
                        continue
                    mid = np.datetime64(sessions[0] + (sessions[1] - sessions[0]) / 2)
                    vix = np.array([x["vix"] for x in found], dtype=float)
                    ivr = np.array([x["iv_rank"] for x in found], dtype=float) * 100
                    entry = np.array([x["entry"] for x in found], dtype="datetime64[ns]")
                    exp = np.array([x["expiry"] for x in found], dtype="datetime64[ns]")
                    yr = entry.astype("datetime64[Y]")
                    masks = []
                    for (v0, v1), (r0, r1) in itertools.product(g["vix"], g["ivr"]):
                        m = np.ones(len(found), dtype=bool)
                        if v0:
                            m &= vix >= v0
                        if v1:
                            m &= vix <= v1
                        if r0 > 0:
                            m &= ivr >= r0
                        if r1 < 100:
                            m &= ivr <= r1
                        masks.append(((v0, v1, r0, r1), m))
                    for xd, stop, target in itertools.product(g["exit"][kind], ex["stop"], ex["target"]):
                        if xd >= (win or dte):
                            continue
                        got = [engine.settle(x, stop, target, xd) for x in found]
                        have = np.array([r is not None for r in got])
                        if not have.any():
                            continue
                        pnl = np.array([r[3] if r else 0.0 for r in got])
                        exit_ = np.array([r[0] if r else x["entry"] for r, x in zip(got, found)], dtype="datetime64[ns]")
                        if not win:                                  # the per-trade file (the Today panel) keeps first-session entries only
                            t_sid.append(np.full(int(have.sum()), len(sets), dtype=np.int32))
                            t_day.append(entry[have].astype("datetime64[D]").astype(np.int32))
                            t_pnl.append(pnl[have].astype(np.float32))
                            sets.append((strat, kind, dte, xd, sd, wd, stop, target))
                        for gate, m in masks:
                            m = m & have
                            if not m.any():
                                continue
                            if win:                                  # any entry day: each expiry is one trade, the average over its entry days
                                idx = np.flatnonzero(m)
                                _, i0, inv, cnt = np.unique(exp[idx], return_index=True, return_inverse=True, return_counts=True)
                                pi = pnl[idx]
                                s = _measure(np.bincount(inv, weights=pi) / cnt, entry[idx][i0], exit_[idx][i0], yr[idx][i0], mid, lot_)
                                wv = pi / cnt[inv]
                                gl = wv[wv <= 0].sum()
                                s[1] = round(100 * float((np.bincount(inv, weights=(pi > 0).astype(float)) / cnt).mean()), 1)
                                s[6] = round(float(pi.min()) * lot_)
                                s[8] = round(float(wv[wv > 0].sum() / -gl), 2) if gl < 0 else None
                            else:
                                s = _measure(pnl[m], entry[m], exit_[m], yr[m], mid, lot_)
                            ok = int(s[0] >= MIN_N[kind] and s[2] > 0 and s[9] > 0 and s[10] > 0)
                            rows.append([strat, kind, dte, win, xd, sd, wd, stop, target, *gate, *s, ok])
    df = pd.DataFrame(rows, columns=COLS)
    DIR.mkdir(parents=True, exist_ok=True)
    old = DIR / f"{symbol}.csv.gz"
    if ONLY and old.exists():
        keep = pd.read_csv(old)
        if "entry_last" not in keep:
            keep["entry_last"] = 0
        df = pd.concat([keep[~keep.strategy.isin(ONLY)], df], ignore_index=True)
    df.to_csv(DIR / f"{symbol}.csv.gz", index=False)
    st = pd.DataFrame(sets, columns=SET_KEYS)
    tr = dict(sid=np.concatenate(t_sid) if t_sid else np.zeros(0, np.int32), day=np.concatenate(t_day) if t_day else np.zeros(0, np.int32),
              pnl=np.concatenate(t_pnl) if t_pnl else np.zeros(0, np.float32))
    tf = DIR / f"{symbol}.trades.npz"
    if ONLY and tf.exists():
        st0, tr0 = _read_trades(tf)
        keep = ~st0.strategy.isin(ONLY).to_numpy()
        renum = np.cumsum(keep) - 1
        km = keep[tr0["sid"]]
        tr = dict(sid=np.concatenate([renum[tr0["sid"][km]].astype(np.int32), tr["sid"] + int(keep.sum())]),
                  day=np.concatenate([tr0["day"][km], tr["day"]]), pnl=np.concatenate([tr0["pnl"][km], tr["pnl"]]))
        st = pd.concat([st0[keep], st], ignore_index=True)
    np.savez_compressed(tf, lot=np.float32(lot or 1), **tr, **{"s_" + k: st[k].to_numpy(dtype="U" if k in ("strategy", "expiry_kind") else np.float32)
                                                                for k in SET_KEYS})
    line = dict(symbol=symbol, at=datetime.now().strftime("%Y-%m-%d %H:%M"), rows=len(df), lot=lot, secs=round(time.time() - t0, 1),
                sessions=[str(sessions[0].date()), str(sessions[1].date())] if sessions else None, strategies=_by_strategy(df))
    return line


def _read_trades(path) -> tuple[pd.DataFrame, dict]:
    z = np.load(path)
    st = pd.DataFrame({k: z["s_" + k] for k in SET_KEYS})
    return st, dict(sid=z["sid"], day=z["day"], pnl=z["pnl"], lot=float(z["lot"]))


def _enough(df: pd.DataFrame) -> pd.DataFrame:
    return df[df.n >= df.expiry_kind.map(MIN_N)]


def _by_strategy(df: pd.DataFrame) -> dict:
    out = {}
    e = _enough(df)
    for strat, g in e.groupby("strategy"):
        ok = g[g.ok == 1]
        out[strat] = dict(tests=len(g), ok=len(ok), made=int((g.total > 0).sum()), median_rs=float(g.per_year_rs.median()),
                          best_rs=float(ok.per_year_rs.max()) if len(ok) else None)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--only", default="", help="comma-separated strategies to run, keeping the saved rows of the others")
    a = ap.parse_args(argv)
    only = tuple(x for x in a.only.split(",") if x)
    if any(x not in STRATEGIES for x in only):
        ap.error("unknown strategy in --only")
    names = data.symbols() if a.all else [s.upper() for s in a.symbols]
    if not names:
        ap.error("give symbols or --all")
    summary = data.read_json(SUMMARY, {})
    DIR.mkdir(parents=True, exist_ok=True)
    with Pool(min(a.jobs, len(names)), initializer=_init, initargs=(only,)) as pool:
        for i, line in enumerate(pool.imap_unordered(_safe, names), 1):
            if "error" in line:
                print(f"[{i}/{len(names)}] {line['symbol']}: FAILED {line['error']}", flush=True)
                continue
            summary[line["symbol"]] = line
            held = sum(v["ok"] for v in line["strategies"].values())
            print(f"[{i}/{len(names)}] {line['symbol']}: {line['rows']} tests, {held} held up, {line['secs']}s", flush=True)
            if i % 20 == 0:
                data.write_json(SUMMARY, summary)
    data.write_json(SUMMARY, summary)


def _init(only):
    global ONLY
    ONLY = only


def _safe(symbol):
    try:
        return run(symbol)
    except Exception as e:  # one bad file must not stop the other underlyings
        return dict(symbol=symbol, error=f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------------------------------------------------------- what the page reads
@lru_cache(maxsize=4)
def _load(symbol: str, mt: float) -> pd.DataFrame:
    df = pd.read_csv(DIR / f"{symbol}.csv.gz")
    if "entry_last" not in df:                   # a file saved before entry windows existed
        df["entry_last"] = 0
    df["entry_last"] = df.entry_last.fillna(0).astype(int)
    return df[COLS] if set(COLS) <= set(df.columns) else df


def load(symbol: str) -> pd.DataFrame | None:
    f = DIR / f"{symbol}.csv.gz"
    return _load(symbol, f.stat().st_mtime) if f.exists() else None


def saved_at(symbol: str) -> str | None:
    return (data.read_json(SUMMARY, {}).get(symbol) or {}).get("at")


def overview(symbol: str) -> list[dict]:
    """One line per strategy for this underlying: tests with enough trades, how many made money, how many held up, the best that held up."""
    df = load(symbol)
    if df is None:
        return []
    e = _enough(df)
    out = []
    for strat in STRATEGIES:
        g = e[e.strategy == strat]
        if g.empty:
            out.append(dict(strategy=strat, tests=0))
            continue
        ok = g[g.ok == 1]
        best = ok.sort_values("per_year_rs").iloc[-1] if len(ok) else None
        out.append(dict(strategy=strat, tests=len(g), made=100 * (g.total > 0).mean(), ok=100 * len(ok) / len(g), n_ok=len(ok),
                        median_rs=g.per_year_rs.median(), best=_row(symbol, best) if best is not None else None))
    return out


def _row(symbol: str, r) -> dict:
    d = {k: (r[k] if k in ("strategy", "expiry_kind") else float(r[k])) for k in KEYS}
    d["entry_dte"], d["entry_last"], d["exit_dte"] = int(d["entry_dte"]), int(d["entry_last"]), int(d["exit_dte"])
    qs = urlencode(dict(symbol=symbol, **d))
    return dict(d, qs=qs, n=int(r.n), win=r.win, total_rs=r.total_rs, per_year_rs=r.per_year_rs, worst_rs=r.worst_rs, dd_rs=r.dd_rs, h1_rs=r.h1_rs,
                h2_rs=r.h2_rs, yrs_pos=int(r.yrs_pos), yrs=int(r.yrs), ok=bool(r.ok))


def top(symbol: str, strategy: str, k: int = 12) -> tuple[list[dict], bool]:
    """The best saved tests of one strategy. Tests that held up come first; if none did, the least bad ones, flagged. Rows whose filters skipped
    nothing repeat another row's result, so only the one with the fewest rules is kept."""
    df = load(symbol)
    if df is None:
        return [], False
    g = _enough(df)
    g = g[g.strategy == strategy]
    if g.empty:
        return [], False
    held = bool((g.ok == 1).any())
    g = g[g.ok == 1] if held else g
    g = g.assign(rules=(g.vix_min > 0).astype(int) + (g.vix_max > 0) + (g.ivr_min > 0) + (g.ivr_max < 100) + (g.stop_pct > 0) + (g.target_pct > 0))
    g = g.sort_values(["rules", "entry_last"]).drop_duplicates(["expiry_kind", "entry_dte", "short_delta", "wing_delta", "n", "total"])
    g = g.sort_values("per_year_rs", ascending=False).head(k)
    return [_row(symbol, r) for _, r in g.iterrows()], held


FIELDS = ("entry_dte", "entry_last", "exit_dte", "short_delta", "wing_delta", "stop_pct", "target_pct", "vix_min", "vix_max", "ivr_min", "ivr_max")


def choices(symbol: str, strategy: str, expiry_kind: str) -> dict:
    """For each setting, the values tried on this underlying, strategy and expiry kind, with the share of tests using that value that held up and
    their median result a year. {field: [dict(value, tests, ok, median_rs, best)]}; best marks the value with the highest share, when any held up."""
    df = load(symbol)
    if df is None:
        return {}
    g = _enough(df)
    g = g[(g.strategy == strategy) & (g.expiry_kind == expiry_kind)]
    out = {}
    for f in FIELDS:
        if g.empty or (f == "short_delta" and strategy not in USES_SHORT) or (f == "wing_delta" and strategy not in USES_WING):
            continue
        opts = [dict(value=float(v), tests=len(x), ok=100 * float((x.ok == 1).mean()), made=100 * float((x.total > 0).mean()),
                     median_rs=float(x.per_year_rs.median())) for v, x in g.groupby(f)]
        hi = max(o["ok"] for o in opts)
        for o in opts:
            o["best"] = hi > 0 and o["ok"] == hi
        out[f] = opts
    return out


def kinds(symbol: str, strategy: str) -> dict:
    """Held-up share per expiry kind, for the Expiry dropdown."""
    df = load(symbol)
    if df is None:
        return {}
    g = _enough(df)
    g = g[g.strategy == strategy]
    return {k: dict(tests=len(x), ok=100 * float((x.ok == 1).mean())) for k, x in g.groupby("expiry_kind")}


@lru_cache(maxsize=3)
def _trades(symbol: str, mt: float):
    return _read_trades(DIR / f"{symbol}.trades.npz")


def like(symbol: str, expiry_kind: str, want: dict) -> dict | None:
    """How every saved setting did in past entries whose conditions matched: want is {condition key: band name} (engine.CONDS).

    Per strategy: the settings with at least MIN_LIKE trades in matching sessions, the share of them that made money there and over all sessions,
    the median result a trade in both, and the setting with the best average in matching sessions. None when no trades are saved."""
    f = DIR / f"{symbol}.trades.npz"
    if not f.exists():
        return None
    st, tr = _trades(symbol, f.stat().st_mtime)
    c = data.conds(symbol)
    if c.empty or not len(st):
        return None
    days = np.unique(tr["day"])
    at = c.reindex(days.astype("datetime64[D]").astype("datetime64[ns]"))
    ok = np.ones(len(days), dtype=bool)
    for k, name in want.items():
        v = at[engine.CONDS[k][1]].to_numpy(float)
        ok &= np.isfinite(v) & engine.in_band(k, name, np.nan_to_num(v))
    m = ok[np.searchsorted(days, tr["day"])]
    n_set = len(st)
    sid, pnl = tr["sid"], tr["pnl"].astype(float) * tr["lot"]
    n_all = np.bincount(sid, minlength=n_set)
    tot_all = np.bincount(sid, weights=pnl, minlength=n_set)
    n = np.bincount(sid[m], minlength=n_set)
    tot = np.bincount(sid[m], weights=pnl[m], minlength=n_set)
    wins = np.bincount(sid[m], weights=(pnl[m] > 0).astype(float), minlength=n_set)
    worst = np.zeros(n_set)
    np.minimum.at(worst, sid[m], pnl[m])
    d = st.assign(n=n, n_all=n_all, avg=np.divide(tot, n, out=np.zeros(n_set), where=n > 0), win=100 * np.divide(wins, n, out=np.zeros(n_set), where=n > 0),
                  avg_all=np.divide(tot_all, n_all, out=np.zeros(n_set), where=n_all > 0), worst=worst)
    d = d[d.expiry_kind == expiry_kind]
    in_kind = np.isin(sid, d.index.to_numpy())
    sessions = dict(like=int(len(np.unique(tr["day"][m & in_kind]))), all=int(len(np.unique(tr["day"][in_kind]))))
    d = d[d.n >= MIN_LIKE[expiry_kind]]
    extra = {}
    for k, name in want.items():
        extra.update(engine.band_rule(k, name))
    rows = []
    for strat in STRATEGIES:
        g = d[d.strategy == strat]
        if g.empty:
            continue
        b = g.sort_values("avg").iloc[-1]
        best = {k: (b[k] if k in ("strategy", "expiry_kind") else float(b[k])) for k in SET_KEYS}
        best["entry_dte"], best["exit_dte"] = int(best["entry_dte"]), int(best["exit_dte"])
        rows.append(dict(strategy=strat, tests=len(g), made=100 * float((g.avg > 0).mean()), made_all=100 * float((g.avg_all > 0).mean()),
                         median=float(g.avg.median()), median_all=float(g.avg_all.median()), trades=int(g.n.median()),
                         best=dict(best, qs=urlencode(dict(symbol=symbol, **best, **extra)), n=int(b.n), win=float(b.win), avg=float(b.avg),
                                   worst=float(b.worst))))
    rows.sort(key=lambda r: (-r["made"], -r["median"]))
    return dict(rows=rows, sessions=sessions, min_n=MIN_LIKE[expiry_kind])


def suggest(symbols: list[str], k: int = 4) -> list[dict]:
    """Candidate rules to store in the live system: for each underlying, the best saved setting that held up in each of the k strategies with
    the largest share of settings that held up. The best of many flatters, so each row carries that share."""
    out = []
    for sym in symbols:
        rows = [o for o in overview(sym) if o.get("tests") and o.get("best")]
        for o in sorted(rows, key=lambda o: -o["ok"])[:k]:
            out.append(dict(symbol=sym, strategy=o["strategy"], share=o["ok"], tests=o["tests"], **{x: o["best"][x] for x in
                            ("qs", "n", "win", "per_year_rs", "worst_rs", "dd_rs", "yrs_pos", "yrs", "expiry_kind", "entry_dte", "entry_last", "exit_dte", "short_delta",
                             "wing_delta", "stop_pct", "target_pct", "vix_min", "vix_max", "ivr_min", "ivr_max")}))
    return out


def across() -> list[dict]:
    """Per strategy over every underlying: tests, share held up, and the underlyings where the largest share held up."""
    s = data.read_json(SUMMARY, {})
    out = []
    for strat in STRATEGIES:
        per = [(sym, v["strategies"][strat]) for sym, v in s.items() if strat in v.get("strategies", {}) and v["strategies"][strat]["tests"]]
        if not per:
            continue
        tests = sum(x["tests"] for _, x in per)
        ok = sum(x["ok"] for _, x in per)
        ranked = sorted(per, key=lambda t: -t[1]["ok"] / t[1]["tests"])
        out.append(dict(strategy=strat, underlyings=len(per), tests=tests, ok=100 * ok / tests, any_ok=sum(1 for _, x in per if x["ok"]),
                        top=[dict(symbol=sym, ok=100 * x["ok"] / x["tests"]) for sym, x in ranked[:6] if x["ok"]]))
    return out


if __name__ == "__main__":
    sys.exit(main())
