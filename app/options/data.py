"""The Options lab's files, read with pandas and cached until the file changes.

OPTIONS_DATA (default ~/fno-agents/data) holds:
    hist/opt_sym/SYMBOL.csv.gz   end-of-day option rows per underlying (opt_hist.py split)
    hist/opt_day.csv.gz          one row per underlying, expiry and session (opt_day.py)
    hist/mkt_day.csv.gz          Nifty and India VIX per session (Nov 2022 onwards)
    hist/vix_hist.csv.gz         India VIX closes before that (vix_hist.py), for the older index chains
    opt_live.json                the live chain snapshot (opt_live.py, from INDmoney)
    opt_trades.json              trades the user marked as taken on the screen
"""
import json
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(os.environ.get("OPTIONS_DATA", str(Path.home() / "fno-agents" / "data")))
SYM_DIR = ROOT / "hist" / "opt_sym"
PANEL = ROOT / "hist" / "opt_day.csv.gz"
MKT = ROOT / "hist" / "mkt_day.csv.gz"
STOCK_DAY = ROOT / "hist" / "stock_day.csv.gz"
LIVE = ROOT / "opt_live.json"
TRADES = ROOT / "opt_trades.json"
WATCH = ROOT / "opt_watch.json"
VIX_OLD = ROOT / "hist" / "vix_hist.csv.gz"
INDICES = ("NIFTY", "BANKNIFTY")
# Every chain is read from here on. (Stock chains were held to Nov 2023 until 2026-12-08, when breaks() began reading adjustment days off the
# strikes themselves.)
STOCK_FROM = pd.Timestamp("2019-01-01")


def _mtime(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


@lru_cache(maxsize=2)
def _panel(mt: float) -> pd.DataFrame:
    p = pd.read_csv(PANEL, parse_dates=["date", "expiry"])
    # a 30-day implied volatility per underlying and its rank within the underlying's own trailing year
    c = p[(p.dte >= 10) & p.atm_iv.notna()].copy()
    c["d30"] = (c.dte - 30).abs()
    iv = c.sort_values("d30").groupby(["symbol", "date"], as_index=False).first()[["symbol", "date", "atm_iv"]].sort_values(["symbol", "date"])
    iv["iv_rank"] = iv.groupby("symbol").atm_iv.transform(lambda x: x.rolling(250, min_periods=120).rank(pct=True))
    return p.merge(iv.rename(columns={"atm_iv": "iv30"}), on=["symbol", "date"], how="left")


def panel(symbol: str) -> pd.DataFrame:
    p = _panel(_mtime(PANEL))
    return p[p.symbol == symbol]


def symbols() -> list[str]:
    """Underlyings with stored chains that still had options on the last stored session, indices first."""
    p = _panel(_mtime(PANEL))
    live = set(p[p.date == p.date.max()].symbol)
    have = {f.name[:-7] for f in SYM_DIR.glob("*.csv.gz")}
    names = sorted(live & have)
    return [s for s in INDICES if s in names] + [s for s in names if s not in INDICES]


def last_session() -> pd.Timestamp | None:
    p = _panel(_mtime(PANEL))
    return p.date.max() if len(p) else None


@lru_cache(maxsize=1)
def _mkt(mt: float) -> pd.DataFrame:
    return pd.read_csv(MKT, parse_dates=["date"]).set_index("date")


def mkt() -> pd.DataFrame:
    return _mkt(_mtime(MKT))


@lru_cache(maxsize=1)
def _vix(mt: float, mt_old: float) -> pd.Series:
    v = mkt().vix
    if not VIX_OLD.exists():
        return v
    old = pd.read_csv(VIX_OLD, parse_dates=["date"]).set_index("date").vix
    return pd.concat([old[old.index < v.index.min()], v])


def vix() -> pd.Series:
    """India VIX per session: the market history's value, and the older closes before it begins."""
    return _vix(_mtime(MKT), _mtime(VIX_OLD))


@lru_cache(maxsize=3)
def _chains(symbol: str, mt: float) -> tuple[dict, float | None]:
    d = pd.read_csv(SYM_DIR / f"{symbol}.csv.gz", parse_dates=["date", "expiry"])
    if symbol not in INDICES:
        d = d[d.date >= STOCK_FROM]
    d["px"] = np.where(d.contracts > 0, d.close, d.settle)
    lots = d.lot.dropna()
    out: dict = {}
    for (day, exp), g in d.groupby(["date", "expiry"], sort=True):
        und = g.und.dropna()
        out.setdefault(day, {})[exp] = (g.cp.to_numpy(), g.strike.to_numpy(), g.px.to_numpy(float), g.contracts.to_numpy(float),
                                        float(und.iloc[0]) if len(und) else np.nan)
    return out, (float(lots.iloc[-1]) if len(lots) else None)


def chains(symbol: str) -> tuple[dict, float | None]:
    """{session: {expiry: (cp, strike, price, contracts, underlying)}} and the latest lot size."""
    f = SYM_DIR / f"{symbol}.csv.gz"
    if not f.exists():
        raise FileNotFoundError(symbol)
    return _chains(symbol, _mtime(f))


@lru_cache(maxsize=1)
def _breaks(mt: float) -> dict:
    d = pd.read_csv(STOCK_DAY, usecols=["date", "symbol", "brk"], parse_dates=["date"])
    return {sym: list(g.date) for sym, g in d[d.brk == 1].groupby("symbol")}


@lru_cache(maxsize=512)
def _strike_breaks(symbol: str, mt: float) -> tuple:
    """Sessions on which an expiry's strikes were replaced: under half of the previous session's strikes are still there. NSE does this on a
    split, bonus, rights issue, demerger or special dividend, and not on a crash, so it marks exactly the days a held option changed terms."""
    d = pd.read_csv(SYM_DIR / f"{symbol}.csv.gz", usecols=["date", "expiry", "strike"], parse_dates=["date", "expiry"])
    out = set()
    for _, x in d.groupby("expiry", sort=False):
        prev = None
        for day, s in x.groupby("date", sort=True).strike:
            s = frozenset(s)
            if prev is not None and len(prev) >= 6 and len(s & prev) < 0.5 * len(prev):
                out.add(day)
            prev = s
    return tuple(sorted(out))


def breaks(symbol: str) -> list:
    """Sessions on which a stock's option terms changed (split, bonus, rights, demerger, special dividend): a trade across one is dropped. Read off
    the strikes, plus the days the per-stock panel flags from the price."""
    if symbol in INDICES:
        return []
    f = SYM_DIR / f"{symbol}.csv.gz"
    seen = set(_strike_breaks(symbol, _mtime(f))) if f.exists() else set()
    if STOCK_DAY.exists():
        seen |= set(_breaks(_mtime(STOCK_DAY)).get(symbol, []))
    return sorted(seen)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    tmp.replace(path)


# ------------------------------------------------------------------------------------------------------------ market conditions per session
MA_DAYS, RV_DAYS, VIX_DAYS = 50, 20, 5


@lru_cache(maxsize=8)
def _conds(symbol: str, mt: float, mt_mkt: float, mt_old: float = 0.0) -> pd.DataFrame:
    p = panel(symbol)
    p = p[p.fwd.notna() & (p.dte >= 0) & ((p.date >= STOCK_FROM) | (symbol in INDICES))]
    if p.empty:
        return pd.DataFrame()
    f = p.pivot_table(index="date", columns="expiry", values="fwd", aggfunc="first").sort_index()
    near = p.sort_values("dte").groupby("date").first()                      # the nearest expiry each session
    cols = f.columns.get_indexer(near.expiry.reindex(f.index))
    rows = np.arange(len(f))
    now = f.to_numpy()[rows, cols]
    prev = np.r_[np.nan, f.to_numpy()[rows[:-1], cols[1:]]]                 # the same expiry a session earlier, so a rollover adds no jump
    r = pd.Series(np.log(now / prev), index=f.index)
    r[r.index.isin(breaks(symbol)) | (r.abs() > 0.3)] = 0.0                  # a split or bonus moves the strikes, not the stock
    r = r.fillna(0.0)
    level = np.exp(r.cumsum())
    out = pd.DataFrame(index=f.index)
    out["px"] = now
    out["trend"] = 100 * (level / level.rolling(MA_DAYS, min_periods=30).mean() - 1)      # % above its 50-session average
    out["rv"] = 100 * r.rolling(RV_DAYS, min_periods=15).std() * np.sqrt(252)             # what it actually moved, a year
    out["iv"] = 100 * near.iv30.reindex(f.index)                                           # what options are priced for, a year
    out["rich"] = out.iv - out.rv
    out["ivr"] = 100 * near.iv_rank.reindex(f.index)
    out["pcr"] = near.pcr.reindex(f.index)
    v = vix().reindex(f.index)                                           # a session with no VIX reading matches no VIX rule, as in the back-test
    out["vix"] = v
    out["vix_chg"] = v - v.shift(VIX_DAYS)
    return out


def conds(symbol: str) -> pd.DataFrame:
    """One row per session: India VIX and its 5-session change, the underlying's IV rank, how far it is above its 50-session average, and its
    30-day implied volatility less the volatility it realised over the last 20 sessions."""
    return _conds(symbol, _mtime(PANEL), _mtime(MKT), _mtime(VIX_OLD))
