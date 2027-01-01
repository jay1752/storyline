"""Pricing, strike picking and the back-test.

A strategy is a list of legs (call or put, a target delta, +1 bought or -1 sold). The back-test enters each expiry at the close of the first
session with ENTRY_DTE or fewer days left, marks the position at every close, and leaves on a stop, a target, a time exit or at expiry. Stops and
targets are a percentage of the premium paid or received. Prices are end-of-day, so a stop fills at that day's close however far past it is;
intraday swings and gaps are not modelled. Costs: a slippage percentage of each leg's premium (and a fixed number of points) per side, exchange
and tax charges, and a flat fee per order.
"""
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from app.options import data

CHG_SELL, CHG_BUY, FEE_RS = 0.0015, 0.0005, 25.0

STRATEGIES = {
    "iron_condor": ("Iron condor (sell a call and a put, buy wings)", "credit"),
    "strangle": ("Short strangle (sell a call and a put, no hedge)", "credit"),
    "iron_fly": ("Iron fly (sell the ATM straddle, buy wings)", "credit"),
    "short_straddle": ("Short straddle (sell the ATM call and put, no hedge)", "credit"),
    "bull_put_spread": ("Bull put spread (sell a put, buy a lower put)", "credit"),
    "bear_call_spread": ("Bear call spread (sell a call, buy a higher call)", "credit"),
    "bull_call_spread": ("Bull call spread (buy the ATM call, sell a higher call)", "debit"),
    "bear_put_spread": ("Bear put spread (buy the ATM put, sell a lower put)", "debit"),
    "long_straddle": ("Long straddle (buy the ATM call and put)", "debit"),
    "long_call": ("Long call (ATM)", "debit"),
    "long_put": ("Long put (ATM)", "debit"),
    "call_calendar": ("Calendar spread (sell this expiry's ATM call, buy the next expiry's)", "debit"),
    "call_ratio": ("Call ratio spread (buy 1 ATM call, sell 2 higher calls)", "credit"),
    "put_ratio": ("Put ratio spread (buy 1 ATM put, sell 2 lower puts)", "credit"),
    "covered_call": ("Covered call (buy the future, sell a higher call)", "credit"),
    "butterfly": ("Call butterfly (sell 2 ATM calls, buy one call each side)", "debit"),
}
USES_SHORT = ("iron_condor", "strangle", "bull_put_spread", "bear_call_spread", "bull_call_spread", "bear_put_spread", "call_ratio", "put_ratio",
              "covered_call", "butterfly")
USES_WING = ("iron_condor", "iron_fly", "bull_put_spread", "bear_call_spread")
RATIOS = ("call_ratio", "put_ratio")


# The market conditions a trade can be filtered on: key -> (name, column in data.conds, bands from low to high as (band, from, to), what the
# bands mean). VIX and IV rank are set on Params as numbers; the other three as a band name (CHOICE). India VIX has three bands because the
# 2019-23 chains showed 14 to 20 and over 20 behave differently for sellers.
INF = float("inf")
CONDS = {
    "vix": ("India VIX", "vix", (("low", -INF, 14.0), ("medium", 14.0, 20.0), ("high", 20.0, INF)), "14 or less / 14 to 20 / 20 or more"),
    "ivr": ("IV rank", "ivr", (("low", -INF, 50.0), ("high", 50.0, INF)), "50 or less / 50 or more"),
    "trend": ("Trend", "trend", (("down", -INF, 0.0), ("up", 0.0, INF)), "price below / above its 50-session average"),
    "rich": ("Option pricing", "rich", (("cheap", -INF, 0.0), ("rich", 0.0, INF)), "options priced for less / more movement than the last 20 sessions had"),
    "vix_dir": ("VIX direction", "vix_chg", (("falling", -INF, 0.0), ("rising", 0.0, INF)), "India VIX below / above its level 5 sessions earlier"),
}
CHOICE = {"trend": "trend", "rich": "rich", "vix_dir": "vix_dir"}


def bands(key: str) -> tuple:
    return CONDS[key][2]


def band(key: str, value) -> str | None:
    """Which band a reading falls in. A reading exactly on an edge counts as the band above it."""
    if value is None or not np.isfinite(value):
        return None
    return [name for name, lo, _ in bands(key) if value >= lo][-1]


def in_band(key: str, name: str, values):
    """Readings (an array) inside the named band; an edge is inside both bands it divides, as it is for the VIX and IV-rank rules."""
    lo, hi = next((lo, hi) for n, lo, hi in bands(key) if n == name)
    v = np.asarray(values, dtype=float)
    return (v >= lo) & (v <= hi)


def band_rule(key: str, name: str) -> dict:
    """The Params fields that make a back-test take only this band."""
    lo, hi = next((lo, hi) for n, lo, hi in bands(key) if n == name)
    if key == "vix":
        return {k: v for k, v in (("vix_min", lo), ("vix_max", hi)) if np.isfinite(v)}
    if key == "ivr":
        return {k: v for k, v in (("ivr_min", lo), ("ivr_max", hi)) if np.isfinite(v)}
    return {CHOICE[key]: name}


@dataclass
class Params:
    symbol: str = "NIFTY"
    strategy: str = "iron_condor"
    expiry_kind: str = "weekly"      # weekly | monthly (stocks have monthly only)
    entry_dte: int = 7
    entry_last: int = 0              # 0 = enter only on the first session with entry_dte or fewer days left. Otherwise the entry window runs down
                                     # to this many days left, and any session in it whose conditions pass is an entry day (one trade an expiry;
                                     # the back-test gives each expiry the average over its entry days)
    exit_dte: int = 0                # 0 holds to expiry
    short_delta: float = 0.16
    wing_delta: float = 0.05
    stop_pct: float = 0.0            # leave when the loss reaches this % of the premium; 0 = no stop
    target_pct: float = 0.0          # leave when the profit reaches this % of the premium; 0 = no target
    vix_min: float = 0.0
    vix_max: float = 0.0             # 0 = no ceiling
    ivr_min: float = 0.0             # the underlying's IV rank in its own year, 0 to 100
    ivr_max: float = 100.0
    slip_pct: float = 0.5            # % of each leg's premium, per side
    slip_pts: float = 0.0
    prem_min: float = 0.0            # credit strategies: enter only when the premium collected is at least this many rupees a lot. Past trades
                                     # are judged at today's price level (premium x today's price / the price then x today's lot)
    trend: str = ""                  # up | down: the underlying against its 50-session average at entry; "" = any
    rich: str = ""                   # rich | cheap: 30-day implied volatility above or below the last 20 sessions' actual; "" = any
    vix_dir: str = ""                # rising | falling: India VIX against 5 sessions earlier; "" = any

    def clean(self) -> "Params":
        self.symbol = self.symbol.upper()
        if self.strategy not in STRATEGIES:
            self.strategy = "iron_condor"
        if self.symbol not in data.INDICES:
            self.expiry_kind = "monthly"
        if self.expiry_kind not in ("weekly", "monthly"):
            self.expiry_kind = "weekly"
        self.entry_dte = int(min(max(self.entry_dte, 1), 90))
        self.exit_dte = int(min(max(self.exit_dte, 0), self.entry_dte - 1))
        self.entry_last = int(max(self.entry_last, 0))
        if self.entry_last:
            self.entry_last = max(self.entry_last, self.exit_dte + 1)
            if self.entry_last >= self.entry_dte:
                self.entry_last = 0
        self.short_delta = min(max(self.short_delta, 0.02), 0.5)
        self.wing_delta = min(max(self.wing_delta, 0.01), 0.45)
        if STRATEGIES[self.strategy][1] != "credit":
            self.prem_min = 0.0
        for k in ("stop_pct", "target_pct", "vix_min", "vix_max", "ivr_min", "slip_pct", "slip_pts", "prem_min"):
            setattr(self, k, max(float(getattr(self, k)), 0.0))
        self.ivr_max = min(max(self.ivr_max, 0.0), 100.0) or 100.0
        for k, attr in CHOICE.items():
            if getattr(self, attr) not in [b[0] for b in bands(k)]:
                setattr(self, attr, "")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


def legs_of(p: Params) -> list[tuple[str, float, int]]:
    """(side, target, signed quantity). Side is C, P or F (the future). The target is a delta (0.5 = the strike nearest the forward), "mirror"
    (as far below the first leg's strike as the previous leg is above it) or "far" (the first leg's strike in the next expiry)."""
    sd, wd = p.short_delta, min(p.wing_delta, p.short_delta * 0.9)
    return {
        "iron_condor": [("C", sd, -1), ("C", wd, 1), ("P", sd, -1), ("P", wd, 1)],
        "strangle": [("C", sd, -1), ("P", sd, -1)],
        "iron_fly": [("C", 0.5, -1), ("C", wd, 1), ("P", 0.5, -1), ("P", wd, 1)],
        "short_straddle": [("C", 0.5, -1), ("P", 0.5, -1)],
        "bull_put_spread": [("P", sd, -1), ("P", wd, 1)],
        "bear_call_spread": [("C", sd, -1), ("C", wd, 1)],
        "bull_call_spread": [("C", 0.5, 1), ("C", sd, -1)],
        "bear_put_spread": [("P", 0.5, 1), ("P", sd, -1)],
        "long_straddle": [("C", 0.5, 1), ("P", 0.5, 1)],
        "long_call": [("C", 0.5, 1)],
        "long_put": [("P", 0.5, 1)],
        "call_calendar": [("C", 0.5, -1), ("C", "far", 1)],
        "call_ratio": [("C", 0.5, 1), ("C", sd, -2)],
        "put_ratio": [("P", 0.5, 1), ("P", sd, -2)],
        "covered_call": [("F", None, 1), ("C", sd, -1)],
        "butterfly": [("C", 0.5, -2), ("C", sd, 1), ("C", "mirror", 1)],
    }[p.strategy]


# ------------------------------------------------------------------------------------------------------------------------ pricing
def ncdf(x):
    x = np.asarray(x, dtype=float)
    t = 1 / (1 + 0.3275911 * np.abs(x) / np.sqrt(2))
    y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-x * x / 2)
    return 0.5 * (1 + np.sign(x) * y)


def b76(f, k, t, v, call):
    sd = v * np.sqrt(t)
    d1 = (np.log(f / k) + sd * sd / 2) / sd
    c = f * ncdf(d1) - k * ncdf(d1 - sd)
    return np.where(call, c, c - f + k)


def implied(px, f, k, t, call):
    px, k = np.asarray(px, dtype=float), np.asarray(k, dtype=float)
    call = np.asarray(call, dtype=bool)
    intrinsic = np.where(call, np.maximum(f - k, 0), np.maximum(k - f, 0))
    ok = (t > 0) & (px > intrinsic + 1e-9) & (px < np.where(call, f, k)) & (f > 0) & (k > 0)
    lo, hi = np.full(px.shape, 0.005), np.full(px.shape, 6.0)
    ks = np.where(ok, k, f)
    for _ in range(40):
        mid = (lo + hi) / 2
        high = b76(f, ks, t, mid, call) > px
        hi = np.where(high, mid, hi)
        lo = np.where(high, lo, mid)
    return np.where(ok, (lo + hi) / 2, np.nan)


def deltas(f, k, t, v, call):
    sd = v * np.sqrt(t)
    d1 = (np.log(f / k) + sd * sd / 2) / sd
    return np.where(call, ncdf(d1), ncdf(d1) - 1)


def forward(cp, strike, px, traded=None):
    """The forward from put-call parity at the strike where call and put are closest, preferring strikes where both traded."""
    c = {k: (p, i) for i, (s, k, p) in enumerate(zip(cp, strike, px)) if s == "C" and np.isfinite(p)}
    best = None
    for i, (s, k, p) in enumerate(zip(cp, strike, px)):
        if s != "P" or k not in c or not np.isfinite(p):
            continue
        both = traded is None or (traded[i] > 0 and traded[c[k][1]] > 0)
        key = (0 if both else 1, abs(c[k][0] - p))
        if best is None or key < best[0]:
            best = (key, k + c[k][0] - p)
    return best[1] if best else np.nan


def pick(cp, strike, px, side, target, f, t, taken=(), memo=None):
    """The strike on one side nearest a target delta (0.5 = nearest the forward). Returns (strike, price, delta) or None.

    memo, when given, keeps this chain's out-of-the-money strikes and deltas per side, so a run over many deltas works them out once."""
    if target >= 0.5 or memo is None or side not in memo:
        m = (cp == side) & np.isfinite(px) & (px > 0)
        k, p = strike[m], px[m]
        if len(k) == 0:
            return None
        if target >= 0.5:
            i = int(np.argmin(np.abs(k - f)))
            return float(k[i]), float(p[i]), 0.5
        otm = (k >= f) if side == "C" else (k <= f)
        k, p = k[otm], p[otm]
        iv = implied(p, f, k, t, side == "C") if len(k) else np.array([])
        d = np.abs(deltas(f, k, t, np.where(np.isnan(iv), 1.0, iv), side == "C")) if len(k) else np.array([])
        d = np.where(np.isnan(iv), 9.0, d)
        if memo is not None:
            memo[side] = (k, p, d)
    else:
        k, p, d = memo[side]
    keep = np.array([x not in taken for x in k], dtype=bool) if len(k) else np.array([], dtype=bool)
    k, p, d = k[keep], p[keep], d[keep]
    if len(k) == 0:
        return None
    i = int(np.argmin(np.abs(d - target)))
    if d[i] == 9.0 or abs(d[i] - target) > 0.6 * target + 0.02:
        return None
    return float(k[i]), float(p[i]), float(d[i])


def _at(cp, strike, px, side, k):
    j = np.flatnonzero((strike == k) & (cp == side))
    return float(px[j[-1]]) if len(j) and np.isfinite(px[j[-1]]) and px[j[-1]] > 0 else None


def build(cp, strike, px, legs, f, t, memo=None, far=None):
    """Turn (side, target, quantity) legs into [(side, strike, price, quantity, delta, far)], or None when a strike cannot be found.
    far is the next expiry's (cp, strike, price), needed only by a calendar; the last field is 1 for a leg in that expiry."""
    out, used = [], {"C": set(), "P": set()}
    for side, target, sign in legs:
        if side == "F":
            out.append(("F", float(f), 0.0, sign, 1.0, 0))       # the future costs no premium; its "strike" is the price it was bought at
            continue
        if target == "far":
            k = out[0][1]
            p = _at(*far, side, k) if far is not None else None
            if p is None:
                return None
            out.append((side, k, p, sign, 0.5, 1))
            continue
        if target == "mirror":
            body, wing = out[0][1], out[-1][1]
            want = 2 * body - wing
            m = (cp == side) & np.isfinite(px) & (px > 0) & (strike < body)
            if not m.any():
                return None
            k = float(strike[m][np.argmin(np.abs(strike[m] - want))])
            if abs(k - want) > 0.25 * abs(wing - body):
                return None
            out.append((side, k, _at(cp, strike, px, side, k), sign, 0.0, 0))
            continue
        got = pick(cp, strike, px, side, target, f, t, used[side], memo)
        if got is None:
            return None
        used[side].add(got[0])
        out.append((side, got[0], got[1], sign, got[2], 0))
    return out


def _far(x) -> bool:
    return len(x) > 5 and bool(x[5])


def payoff(legs, s):
    """Value at expiry of the legs at spot s, before the premium. A leg in the next expiry is left out: it is sold at its market price instead."""
    return sum(x[3] * ((s - x[1]) if x[0] == "F" else max(s - x[1], 0) if x[0] == "C" else max(x[1] - s, 0)) for x in legs if not _far(x))


def base_of(strategy: str, legs) -> float:
    """What stops and targets are a percentage of: the net premium, or for a ratio spread (whose net is near zero) the premium of the sold legs."""
    if strategy in RATIOS:
        return sum(-x[3] * x[2] for x in legs if x[3] < 0)
    return abs(sum(x[3] * x[2] for x in legs))


def risk(legs):
    """Premium (positive = paid), the worst and best result at expiry and the break-evens. None where a side is open-ended or not known."""
    net = sum(x[3] * x[2] for x in legs)
    if any(_far(x) for x in legs):                               # a calendar: the bought option outlives the sold one, so only the debit is known
        return dict(net=net, max_loss=net if net > 0 else None, max_gain=None, breakevens=[])
    ks = sorted({x[1] for x in legs})
    calls = sum(x[3] for x in legs if x[0] == "C")
    puts = sum(x[3] for x in legs if x[0] == "P")
    futs = sum(x[3] for x in legs if x[0] == "F")
    pts = [0.0] + ks + [ks[-1] * 3]
    vals = [payoff(legs, s) - net for s in pts]
    # an uncovered sold call, a sold put or a held future: the loss is large or unlimited, so it is not shown as a capped figure
    max_loss = None if calls + futs < 0 or puts < 0 or futs > 0 else -min(vals)
    max_gain = None if calls + futs > 0 else max(vals)
    be = []
    grid = np.linspace(ks[0] * 0.5, ks[-1] * 1.5, 4001)
    v = -net + sum(x[3] * ((grid - x[1]) if x[0] == "F" else np.maximum(grid - x[1], 0) if x[0] == "C" else np.maximum(x[1] - grid, 0)) for x in legs)
    for i in np.where(np.sign(v[:-1]) != np.sign(v[1:]))[0]:
        be.append(float(grid[i] - v[i] * (grid[i + 1] - grid[i]) / (v[i + 1] - v[i])))
    return dict(net=net, max_loss=max_loss, max_gain=max_gain, breakevens=be)


def leg_text(x) -> str:
    q = f"{'+' if x[3] > 0 else '−'}{abs(x[3]) if abs(x[3]) != 1 else ''}{'×' if abs(x[3]) != 1 else ''}"
    return f"{q}FUT@{x[1]:.0f}" if x[0] == "F" else f"{q}{x[1]:g}{x[0]}{' next' if _far(x) else ''}"


FUT_COST = 0.0003                                                # a side, of the future's price: slippage, STT and exchange charges


def leg_cost(px, sign, p: Params, lot, x=None):
    """Cost of trading one leg, in points. x is the leg, given so a future is charged on its own price and a 2-lot leg twice."""
    q = abs(x[3]) if x is not None else 1
    if x is not None and x[0] == "F":
        return q * (FUT_COST * x[1] + FEE_RS / (lot or 1))
    return q * (p.slip_pts + p.slip_pct / 100 * px + (CHG_SELL if sign < 0 else CHG_BUY) * px) + FEE_RS / (lot or 1)


def monthly_only(exps):
    s = pd.Series(sorted(exps))
    return set(s.groupby([s.dt.year, s.dt.month]).max())


# ------------------------------------------------------------------------------------------------------------------------ the back-test
def paths(p: Params, memo: dict | None = None) -> tuple[list[dict], float | None, tuple | None]:
    """Every entry the strike rule finds, each with its daily marks to expiry, before any stop, target, time exit or filter.

    Only the underlying, strategy, expiry kind, entry window, deltas and slippage matter here, so one call serves every exit and filter setting
    (settle below). memo is a dict a caller keeps across calls on one underlying. Returns (trades, lot, (first session, last session))."""
    ch, lot = data.chains(p.symbol)
    pan = data.panel(p.symbol)
    info = {(r.date, r.expiry): (r.fwd, r.atm_iv, r.iv_rank) for r in pan.itertuples()}
    vix = data.vix()
    cond = data.conds(p.symbol)
    cond = {d: (r.trend, r.rich, r.vix_chg) for d, r in zip(cond.index, cond.itertuples())} if len(cond) else {}
    days = sorted(ch)
    # A stock's lot is not stored for the older chains and its price level moves through splits and re-rated lots, so a stock trade is restated
    # at today's price: every amount is multiplied by (today's price / the price at entry). Index trades stay in their own points.
    c_px = data.conds(p.symbol)
    now_px = float(c_px.px.dropna().iloc[-1]) if p.symbol not in data.INDICES and len(c_px) and c_px.px.notna().any() else None
    px_now = float(c_px.px.dropna().iloc[-1]) if len(c_px) and c_px.px.notna().any() else None        # for the premium rule, indices too
    exps = sorted({e for d in days for e in ch[d]})
    if p.expiry_kind == "monthly":
        exps = sorted(monthly_only(exps))
    dayset = set(days)
    spec = legs_of(p)
    needs_far = any(x[1] == "far" for x in spec)
    far_e = None
    brk = data.breaks(p.symbol)
    out = []
    for e in exps:
        if e not in dayset:
            continue                                         # the expiry day is not stored yet: the trade is still open
        live = [d for d in days if d <= e and e in ch[d]]
        first = next((d for d in live if 0 < (e - d).days <= p.entry_dte), None)
        if first is None:
            continue
        # one entry an expiry: the first session inside the window. With an entry window (entry_last) every session of the window is kept
        # as a candidate, and the back-test takes the first one whose conditions pass.
        cands = [d for d in live if p.entry_last <= (e - d).days <= p.entry_dte] if p.entry_last else [first]
        for entry in cands:
            if (entry, e) not in info:
                continue
            if any(entry < b <= e for b in brk):
                continue                                         # a split or bonus inside the trade: the strikes were adjusted
            f, iv, ivr = info[(entry, e)]
            t = (e - entry).days / 365
            cp, strike, px, _, _ = ch[entry][e]
            if not np.isfinite(f):
                continue
            far = None
            if needs_far:
                far_e = next((x for x in exps if x > e), None)
                if far_e is None or far_e not in ch[entry]:
                    continue
                far = ch[entry][far_e][:3]
            legs = build(cp, strike, px, spec, f, t, None if memo is None else memo.setdefault((entry, e), {}), far)
            if legs is None:
                continue
            r = risk(legs)
            if needs_far:                                        # an untraded next-expiry option carries a stale price: no calendar without a real one
                fc = ch[entry][far_e]
                j = np.flatnonzero((fc[1] == legs[0][1]) & (fc[0] == legs[0][0]))
                if r["net"] <= 0 or not len(j) or not fc[3][j[-1]] > 0:
                    continue
            base = base_of(p.strategy, legs)
            if base <= 0:
                continue
            cost_in = sum(leg_cost(x[2], x[3], p, lot, x) for x in legs)
            last = [x[2] for x in legs]

            def mark(d):
                near = ch[d][e]
                for i, x in enumerate(legs):
                    if x[0] == "F":
                        fd = info.get((d, e), (np.nan,))[0]
                        if np.isfinite(fd):
                            last[i] = float(fd) - x[1]
                        continue
                    c = ch[d].get(far_e) if _far(x) else near
                    v = _at(c[0], c[1], c[2], x[0], x[1]) if c is not None else None
                    if v is not None:
                        last[i] = v

            marks, final = [], None                              # marks: (session, days left, result in points, cost to close)
            for d in live[live.index(entry) + 1:]:
                und = ch[d][e][4]
                if d == e:
                    spot = und if np.isfinite(und) else info.get((d, e), (np.nan,))[0]
                    if np.isfinite(spot):
                        mark(d)                                  # a next-expiry leg is sold at this close
                        held = [(i, x) for i, x in enumerate(legs) if _far(x)]
                        final = payoff(legs, spot) + sum(x[3] * last[i] for i, x in held) - r["net"] - sum(leg_cost(last[i], -x[3], p, lot, x) for i, x in held)
                    break
                mark(d)
                pnl = sum(x[3] * (last[i] - x[2]) for i, x in enumerate(legs))
                marks.append((d, (e - d).days, pnl, sum(leg_cost(last[i], -x[3], p, lot, x) for i, x in enumerate(legs))))
            tr_, rich_, vchg_ = cond.get(entry, (np.nan, np.nan, np.nan))
            k = now_px / f if now_px and f > 0 else 1.0
            if k != 1.0:
                marks = [(d, dl, pnl * k, co * k) for d, dl, pnl, co in marks]
                final = None if final is None else final * k
                base, cost_in = base * k, cost_in * k
                r = dict(r, net=r["net"] * k, max_loss=None if r["max_loss"] is None else r["max_loss"] * k)
            out.append(dict(entry=entry, expiry=e, first=entry == first, dte=(e - entry).days, fwd=f, iv=iv, iv_rank=ivr, vix=vix.get(entry, np.nan), trend=tr_, rich=rich_,
                            vix_chg=vchg_, scale=k, premium=-r["net"],
                            prem_now=-r["net"] * (px_now / f if px_now and f > 0 and k == 1.0 else 1.0),
                            base=base, max_loss=r["max_loss"], cost_in=cost_in, marks=marks, final=final, legs=" / ".join(leg_text(x) for x in legs)))
    return out, lot, ((days[0], days[-1]) if days else None)


def settle(tr: dict, stop_pct: float, target_pct: float, exit_dte: int):
    """Apply the exits to one path: (exit session, why, worst mark, result in points after costs), or None when the trade never starts or closes."""
    if tr["dte"] <= exit_dte:
        return None
    worst, base = 0.0, tr["base"]
    for d, dte, pnl, cost_out in tr["marks"]:
        worst = min(worst, pnl)
        why = "stop" if stop_pct and pnl <= -stop_pct / 100 * base else \
            "target" if target_pct and pnl >= target_pct / 100 * base else \
            "time" if dte <= exit_dte else None
        if why:
            return d, why, worst, pnl - tr["cost_in"] - cost_out
    if tr["final"] is None:
        return None
    return tr["expiry"], "expiry", worst, tr["final"] - tr["cost_in"]


def passes(p: Params, vix, ivr, trend, rich, vix_chg, prem_rs=None) -> bool | None:
    """The rule's entry conditions on one session's readings (ivr is 0 to 100; prem_rs the premium collected, rupees a lot). None when a
    reading the rule needs is missing."""
    need = []
    if p.prem_min:
        need.append((prem_rs, lambda v: v >= p.prem_min))
    if p.vix_min or p.vix_max:
        need.append((vix, lambda v: (not p.vix_min or v >= p.vix_min) and (not p.vix_max or v <= p.vix_max)))
    if p.ivr_min > 0 or p.ivr_max < 100:
        need.append((ivr, lambda v: p.ivr_min <= v <= p.ivr_max))
    for k, attr in CHOICE.items():
        if getattr(p, attr):
            need.append(({"trend": trend, "rich": rich, "vix_dir": vix_chg}[k], lambda v, k=k, attr=attr: bool(in_band(k, getattr(p, attr), v))))
    ok = True
    for v, test in need:
        if v is None or not np.isfinite(v):
            return None
        ok = ok and bool(test(float(v)))
    return ok


def backtest(p: Params) -> dict:
    found, lot, sessions = paths(p)
    trades = []
    for tr in found:
        got = settle(tr, p.stop_pct, p.target_pct, p.exit_dte)
        if got is None:
            continue
        exit_day, why, worst, pnl = got
        trades.append(dict(entry=tr["entry"], expiry=tr["expiry"], dte=tr["dte"], exit=exit_day, why=why, days=(exit_day - tr["entry"]).days, fwd=tr["fwd"],
                           iv=tr["iv"], iv_rank=tr["iv_rank"], vix=tr["vix"], trend=tr["trend"], rich=tr["rich"], vix_chg=tr["vix_chg"], premium=tr["premium"], prem_now=tr["prem_now"], max_loss=tr["max_loss"], worst_mark=worst,
                           pnl=pnl, legs=tr["legs"]))
    t = pd.DataFrame(trades)
    if t.empty:
        return dict(params=p, lot=lot, n_all=0, taken=t, all=t, stats=None, sessions=sessions)
    gate = pd.Series(True, index=t.index)
    if p.vix_min:
        gate &= t.vix >= p.vix_min
    if p.vix_max:
        gate &= t.vix <= p.vix_max
    if p.ivr_min > 0:
        gate &= t.iv_rank * 100 >= p.ivr_min
    if p.ivr_max < 100:
        gate &= t.iv_rank * 100 <= p.ivr_max
    for k, attr in CHOICE.items():
        if getattr(p, attr):
            gate &= in_band(k, getattr(p, attr), t[CONDS[k][1]])
    if p.prem_min:
        gate &= t.prem_now * (lot or 1) >= p.prem_min
    t["taken"] = gate.fillna(False)
    by_day = None
    if p.entry_last:                                         # an entry window: any session in it whose conditions pass is an entry day. One
        t = t.sort_values(["expiry", "entry"]).reset_index(drop=True)      # trade an expiry, so each entry day weighs 1 / the expiry's entry days
        t["w"] = 1 / t.groupby("expiry").entry.transform("count")
        taken = t[t.taken].reset_index(drop=True)
        taken["w"] = 1 / taken.groupby("expiry").entry.transform("count")
        taken["late"] = taken.groupby("expiry").cumcount()
        by_day = []
        for name, lo, hi in (("First day the checks passed", 0, 0), ("1 to 2 entry days later", 1, 2), ("3 to 5 later", 3, 5), ("6 to 8 later", 6, 8), ("9 or more later", 9, 999)):
            g = taken[(taken.late >= lo) & (taken.late <= hi)]
            if len(g):
                by_day.append(dict(name=name, n=len(g), win=100 * (g.pnl > 0).mean(), avg=g.pnl.mean(), avg_rs=g.pnl.mean() * (lot or 1), worst_rs=g.pnl.min() * (lot or 1)))
        n_all = t.expiry.nunique()
    else:
        taken = t[t.taken].reset_index(drop=True)
        n_all = len(t)
    return dict(params=p, lot=lot, n_all=n_all, taken=taken, all=t, stats=stats(taken, lot), all_stats=stats(t, lot), by_day=by_day,
                by_vix=by_edges(t, "vix", [0, 12, 14, 16, 20, 30, 100], lot), by_ivr=by_edges(t.assign(r=t.iv_rank * 100), "r", [0, 20, 40, 60, 80, 100.01], lot),
                by_cond=[dict(key=k, name=CONDS[k][0], what=CONDS[k][3], rows=two_bands(t, k, lot)) for k in CHOICE],
                by_year=by_year(taken, lot), sessions=sessions)


def _w(t: pd.DataFrame) -> pd.Series:
    """Each row's weight: 1, or with an entry window 1 / the expiry's entry days, so every expiry counts as one trade."""
    return t.w if "w" in t else pd.Series(1.0, index=t.index)


def _per(t: pd.DataFrame) -> pd.Series:
    """One result a trade, in order: with an entry window, the expiry's average over its entry days."""
    return (t.w * t.pnl).groupby(t.expiry, sort=False).sum() if "w" in t else t.pnl


def _agg(g: pd.DataFrame, lot) -> dict:
    w = _w(g)
    tot = float((w * g.pnl).sum())
    return dict(n=int(round(w.sum())) or 1, win=100 * float(w[g.pnl > 0].sum() / w.sum()), avg=tot / float(w.sum()), total_rs=tot * (lot or 1))


def stats(t: pd.DataFrame, lot) -> dict | None:
    if t.empty:
        return None
    lot = lot or 1
    w = _w(t)
    W, wp = float(w.sum()), w * t.pnl
    eq = _per(t).cumsum()
    dd = float((eq - eq.cummax().clip(lower=0)).min())
    up = t.pnl > 0
    gw, gl, total = float(wp[up].sum()), float(wp[~up].sum()), float(wp.sum())
    ml = t.max_loss.dropna()
    why = {k: int(round(v)) for k, v in w.groupby(t.why).sum().sort_values(ascending=False).items() if round(v)}
    return dict(n=int(round(W)), entries=len(t), win=100 * float(w[up].sum()) / W, avg=total / W, total=total, worst=t.pnl.min(), best=t.pnl.max(), dd=dd,
                avg_win=gw / float(w[up].sum()) if up.any() else 0.0, avg_loss=gl / float(w[~up].sum()) if (~up).any() else 0.0,
                pf=(gw / -gl) if gl < 0 else None, days=float((w * t.days).sum()) / W, premium=float((w * t.premium).sum()) / W,
                max_loss=float((w * t.max_loss).sum()) / W if len(ml) == len(t) else None, total_rs=total * lot, worst_rs=t.pnl.min() * lot, dd_rs=dd * lot,
                avg_rs=total / W * lot, why=why,
                per_year_rs=total * lot / max((t.exit.max() - t.entry.min()).days / 365, 0.25))


def by_edges(t: pd.DataFrame, col: str, edges, lot) -> list[dict]:
    out = []
    cut = pd.cut(t[col], edges, right=False)
    for b, g in t.groupby(cut, observed=True):
        out.append(dict(lo=b.left, hi=b.right, **_agg(g, lot)))
    return out


def two_bands(t: pd.DataFrame, key: str, lot) -> list[dict]:
    col = t[CONDS[key][1]]
    out = []
    for name, g in [(n, t[(col >= lo) & (col < hi)]) for n, lo, hi in reversed(bands(key))]:
        if len(g):
            out.append(dict(band=name, **_agg(g, lot)))
    return out


def by_year(t: pd.DataFrame, lot) -> list[dict]:
    return [dict(year=int(y), **_agg(g, lot), worst_rs=g.pnl.min() * (lot or 1)) for y, g in t.groupby(t.entry.dt.year)]


def equity_svg(t: pd.DataFrame, lot, w=720, h=180) -> str:
    """The running total in rupees a lot, as a small server-drawn line."""
    per = _per(t)
    if len(per) < 2:
        return ""
    y = (per.cumsum() * (lot or 1)).to_numpy()
    y = np.concatenate([[0.0], y])
    lo, hi = min(y.min(), 0), max(y.max(), 0)
    span = (hi - lo) or 1
    pad = 6
    xs = np.linspace(pad, w - pad, len(y))
    ys = h - pad - (y - lo) / span * (h - 2 * pad)
    zero = h - pad - (0 - lo) / span * (h - 2 * pad)
    pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in zip(xs, ys))
    return (f'<svg viewBox="0 0 {w} {h}" class="opt-eq" role="img" aria-label="Running total, rupees a lot" preserveAspectRatio="none">'
            f'<line x1="0" x2="{w}" y1="{zero:.1f}" y2="{zero:.1f}" class="opt-eq0"/><polyline points="{pts}" class="opt-eql {"up" if y[-1] >= 0 else "down"}"/></svg>')
