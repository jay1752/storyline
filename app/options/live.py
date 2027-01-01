"""The live side of the Options lab: the chain snapshot, the entry check and the open-trade check.

The app cannot reach INDmoney itself (it is a Claude connector), so the snapshot is a file, opt_live.json, that ~/fno-agents/scripts/opt_live.py
writes from INDmoney's option chain whenever Claude is asked to refresh it, and that app.options.feed writes from NSE's own pages (the Refresh
button and the background loop). Every reading here carries the snapshot's time, and nothing is
treated as live once it is older than STALE_MIN minutes.

    {"NIFTY": {"spot": 25698.9, "spot_at": "...", "expiry_list": ["2026-12-08", ...],
               "chains": {"2026-12-08": {"at": "2026-12-05 11:22:31", "lot": 65, "rows": [{"k": 25600, "c": [ltp, bid, ask, oi], "p": [...]}]}}},
     "VIX": {"value": 15.3, "at": "..."}}
"""
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from app.options import data, engine
from app.options.engine import Params

IST = timezone(timedelta(hours=5, minutes=30))
STALE_MIN = 20


def now_ist() -> datetime:
    return datetime.now(IST)


def _age_min(at: str | None) -> float | None:
    if not at:
        return None
    try:
        t = datetime.fromisoformat(at.replace(" ", "T"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return (now_ist() - t).total_seconds() / 60


def _age_text(mins: float | None) -> str:
    if mins is None:
        return "time unknown"
    if mins < 90:
        return f"{mins:.0f} min ago"
    if mins < 48 * 60:
        return f"{mins / 60:.0f} hours ago"
    return f"{mins / 1440:.0f} days ago"


def snapshot(symbol: str) -> dict | None:
    return data.read_json(data.LIVE, {}).get(symbol)


def _arrays(rows):
    """Chain rows to the arrays the engine reads: side, strike, mid price, and the bid and ask per (side, strike)."""
    cp, k, mid, quote = [], [], [], {}
    for r in rows:
        for side, q in (("C", r.get("c")), ("P", r.get("p"))):
            if not q:
                continue
            ltp, bid, ask = (q + [None, None, None])[:3]
            m = (bid + ask) / 2 if bid and ask and ask >= bid else ltp
            if not m or m <= 0:
                continue
            cp.append(side)
            k.append(float(r["k"]))
            mid.append(float(m))
            quote[(side, float(r["k"]))] = dict(ltp=ltp, bid=bid or ltp, ask=ask or ltp)
    return np.array(cp), np.array(k), np.array(mid), quote


def _vix(snap_all: dict) -> dict:
    v = snap_all.get("VIX")
    age = _age_min(v.get("at")) if v else None
    if v and age is not None and age < 24 * 60:
        return dict(value=float(v["value"]), label=f"{v.get('src', 'INDmoney')}, {_age_text(age)}", live=True)
    m = data.mkt().vix.dropna()
    return dict(value=float(m.iloc[-1]), label=f"close of {m.index[-1]:%d %b}", live=False) if len(m) else dict(value=None, label="not stored", live=False)


def _iv_rank(symbol: str) -> dict:
    p = data.panel(symbol).dropna(subset=["iv_rank"])
    if p.empty:
        return dict(value=None, label="under 120 sessions of history")
    r = p.sort_values("date").iloc[-1]
    return dict(value=100 * float(r.iv_rank), iv=100 * float(r.iv30), label=f"close of {r.date:%d %b}")


def conditions(symbol: str, snap_all: dict | None = None) -> list[dict]:
    """Today's reading of every condition in engine.CONDS: the last stored close, with India VIX from the live snapshot when it is fresh."""
    snap_all = data.read_json(data.LIVE, {}) if snap_all is None else snap_all
    c = data.conds(symbol)
    if c.empty:
        return []
    r, day = c.iloc[-1], c.index[-1]
    v = _vix(snap_all)
    asof = f"close of {day:%d %b}"
    vix5 = c.vix.iloc[-1 - data.VIX_DAYS] if len(c) > data.VIX_DAYS else np.nan
    vals = {
        "vix": (v["value"], f"{v['value']:.2f}" if v["value"] is not None else "—", v["label"]),
        "ivr": (r.ivr, f"{r.ivr:.0f}", asof),
        "trend": (r.trend, f"{abs(r.trend):.1f}% {'above' if r.trend >= 0 else 'below'}", f"its {data.MA_DAYS}-session average · {asof}"),
        "rich": (r.rich, f"{r.iv:.1f}% priced, {r.rv:.1f}% actual", f"a year, over the last {data.RV_DAYS} sessions · {asof}"),
        "vix_dir": ((v["value"] - vix5) if v["value"] is not None else np.nan,
                    f"{(v['value'] - vix5):+.2f}" if v["value"] is not None and np.isfinite(vix5) else "—", f"against {data.VIX_DAYS} sessions earlier"),
    }
    out = []
    for k, (name, _, _, what) in engine.CONDS.items():
        x, text, note = vals[k]
        x = None if x is None or not np.isfinite(x) else float(x)
        out.append(dict(key=k, name=name, value=x, text=text if x is not None else "—", band=engine.band(k, x), note=note, what=what))
    return out


def gates(p: Params, snap_all: dict) -> list[dict]:
    out = []
    v = _vix(snap_all)
    if p.vix_min or p.vix_max:
        rule = " and ".join(x for x in (f"at least {p.vix_min:g}" if p.vix_min else "", f"at most {p.vix_max:g}" if p.vix_max else "") if x)
        ok = v["value"] is not None and (not p.vix_min or v["value"] >= p.vix_min) and (not p.vix_max or v["value"] <= p.vix_max)
        out.append(dict(name="India VIX", rule=rule, value=f"{v['value']:.2f}" if v["value"] is not None else "—", note=v["label"], ok=ok))
    else:
        out.append(dict(name="India VIX", rule="no rule set", value=f"{v['value']:.2f}" if v["value"] is not None else "—", note=v["label"], ok=None))
    r = _iv_rank(p.symbol)
    if p.ivr_min > 0 or p.ivr_max < 100:
        ok = r["value"] is not None and p.ivr_min <= r["value"] <= p.ivr_max
        out.append(dict(name="IV rank in its own year", rule=f"{p.ivr_min:g} to {p.ivr_max:g}", value=f"{r['value']:.0f}" if r["value"] is not None else "—",
                        note=r["label"], ok=ok))
    else:
        out.append(dict(name="IV rank in its own year", rule="no rule set", value=f"{r['value']:.0f}" if r["value"] is not None else "—", note=r["label"], ok=None))
    for c in conditions(p.symbol, snap_all):
        want = getattr(p, engine.CHOICE.get(c["key"], ""), "") if c["key"] in engine.CHOICE else ""
        if want:
            out.append(dict(name=c["name"], rule=want, value=c["band"] or "—", note=f"{c['text']} · {c['note']}", ok=c["band"] == want))
    return out


def check_entry(p: Params) -> dict:
    """Does today match the rule the back-test used, and if so which strikes at which prices."""
    snap_all = data.read_json(data.LIVE, {})
    s = snap_all.get(p.symbol)
    out = dict(gates=gates(p, snap_all), snap=None, verdict="NO DATA", tone="off", reason="", legs=None)
    if not s or not s.get("chains"):
        out["reason"] = f"No live chain is saved for {p.symbol}. Press Refresh live data."
        return out
    today = pd.Timestamp(now_ist().date())
    exps = sorted(pd.Timestamp(e) for e in s.get("expiry_list", []) or s["chains"].keys())
    if p.expiry_kind == "monthly":
        exps = sorted(engine.monthly_only(exps))
    window = [e for e in exps if p.exit_dte < (e - today).days <= p.entry_dte and (e - today).days > 0 and (e - today).days >= p.entry_last]
    shut = [e for e in exps if p.entry_last and 0 < (e - today).days < p.entry_last]         # expiries whose entry window has closed
    out["snap"] = dict(spot=s.get("spot"), spot_at=s.get("spot_at"), expiries=sorted(s["chains"].keys()))
    if not window:
        nxt = next((e for e in exps if (e - today).days > p.entry_dte), None)
        out.update(verdict="WAIT", tone="wait",
                   reason=((f"The entry window for the {max(shut):%d %b} expiry ({p.entry_dte} to {p.entry_last} days left) has closed. " if shut else
                            f"No {p.expiry_kind} expiry is {p.entry_dte} or fewer days away. ") +
                           (f"The next one, {nxt:%d %b}, comes into the window on {nxt - pd.Timedelta(days=p.entry_dte):%a %d %b}."
                            if nxt is not None else "No later expiry is listed.")))
        return out
    e = max(window)
    dte = (e - today).days
    key = e.strftime("%Y-%m-%d")
    out["expiry"], out["dte"] = e, dte
    ch = s["chains"].get(key)
    if not ch:
        out.update(verdict="NO DATA", reason=f"The rule would use the {e:%d %b} expiry ({dte} days), but no live chain is saved for it. "
                                             f"Press Refresh live data.")
        return out
    age = _age_min(ch.get("at"))
    out["age"], out["age_text"], out["stale"] = age, _age_text(age), (age is None or age > STALE_MIN)
    out["src"] = ch.get("src") or "INDmoney"
    cp, k, mid, quote = _arrays(ch["rows"])
    f = engine.forward(cp, k, mid)
    t = max(dte, 0.5) / 365
    spec = engine.legs_of(p)
    far = fquote = far_e = None
    if any(x[1] == "far" for x in spec):                     # a calendar also needs the next expiry's chain
        far_e = next((x for x in exps if x > e), None)
        fch = s["chains"].get(far_e.strftime("%Y-%m-%d")) if far_e is not None else None
        if not fch:
            out.update(verdict="NO DATA", reason=f"A calendar also needs the next expiry's chain"
                                                 f"{f' ({far_e:%d %b})' if far_e is not None else ''}. Press Refresh live data.")
            return out
        fcp, fk, fmid, fquote = _arrays(fch["rows"])
        far = (fcp, fk, fmid)
        fage = _age_min(fch.get("at"))
        out["stale"] = out["stale"] or fage is None or fage > STALE_MIN
        out["far_expiry"] = far_e
    legs = engine.build(cp, k, mid, spec, f, t, None, far) if np.isfinite(f) else None
    if legs is None:
        out.update(verdict="NO DATA", reason="The saved chain does not reach the strikes this rule needs (the wings are outside it). Press "
                                             "Refresh live data.")
        return out
    lot = ch.get("lot") or 1
    ex, shown = [], []
    for x in legs:
        side, strike, sign = x[0], x[1], x[3]
        if side == "F":                                      # the future: priced at the chain's forward, no premium
            ex.append(x)
            shown.append(dict(side="F", strike=strike, px=strike, sign=sign, delta=1.0, bid=strike, ask=strike, far=False, cash=0.0))
            continue
        q = (fquote if x[5] else quote)[(side, strike)]
        px = float(q["bid"] if sign < 0 else q["ask"])
        ex.append((side, strike, px, sign, x[4], x[5]))
        shown.append(dict(side=side, strike=strike, px=px, sign=sign, delta=x[4], bid=q["bid"], ask=q["ask"], far=bool(x[5]), cash=-sign * px * lot))
    r = engine.risk(ex)
    base = engine.base_of(p.strategy, ex)
    if p.prem_min:
        got = -r["net"] * lot
        out["gates"].append(dict(name="Premium collected", rule=f"at least ₹{p.prem_min:,.0f} a lot", value=f"₹{got:,.0f}" if got > 0 else f"a debit of ₹{-got:,.0f}",
                                 note="selling at the bid and buying at the ask now", ok=bool(got >= p.prem_min)))
    atm = engine.pick(cp, k, mid, "C", 0.5, f, t)
    iv = float(engine.implied(np.array([atm[1]]), f, np.array([atm[0]]), t, True)[0]) if atm else None
    out.update(lot=lot, fwd=f, iv=100 * iv if iv and np.isfinite(iv) else None, net=r["net"], credit=r["net"] < 0, premium_rs=abs(r["net"]) * lot,
               base=base, max_loss=r["max_loss"], max_loss_rs=r["max_loss"] * lot if r["max_loss"] is not None else None,
               max_gain_rs=r["max_gain"] * lot if r["max_gain"] is not None else None, breakevens=r["breakevens"],
               legs=shown, exits=exit_rules(p, base, lot, e))
    # was today the session the back-test would have entered on?
    last = data.last_session()
    prev_bd = today - pd.tseries.offsets.BDay(1)                 # the stored history can lag a session: never look further back than the last weekday
    prev = max(last, prev_bd) if last is not None and last < today else today - pd.Timedelta(days=1)
    first_day = (e - prev).days > p.entry_dte
    failed = [g for g in out["gates"] if g["ok"] is False]
    weekend = today.weekday() >= 5
    win = bool(p.entry_last)
    earlier = _earlier_pass(p, e, today) if win and not first_day else None
    closed = win and dte < p.entry_last
    out["first_day"] = (not closed) if win else first_day
    out["window"] = dict(first=p.entry_dte, last=p.entry_last, until=e - pd.Timedelta(days=p.entry_last), closed=closed, earlier=earlier) if win else None
    span = f"{p.entry_dte} to {p.entry_last} days left"
    if closed:
        out.update(verdict="LATE", tone="wait", reason=f"The entry window for the {e:%d %b} expiry ({span}) has closed: {dte} days are left. "
                                                       f"The back-test took no trade this late.")
    elif failed:
        more = (f" The window stays open until {out['window']['until']:%a %d %b}: any session in it on which every condition passes is an entry day."
                if win and dte > p.entry_last else "")
        out.update(verdict="NO ENTRY", tone="no", reason="Fails: " + "; ".join(f"{g['name']} is {g['value']} (rule: {g['rule']})" for g in failed) + "." + more)
    elif weekend:
        out.update(verdict="MARKET CLOSED", tone="wait", reason="The rule's conditions hold on the last prices, but the market is closed today. Check again when it opens.")
    elif out["stale"]:
        out.update(verdict="REFRESH", tone="wait", reason=f"The conditions hold, but the chain was saved {out['age_text']}. Refresh before acting on these prices.")
    elif win:
        out.update(verdict="ENTER", tone="yes", reason=f"Every condition passes and {dte} days are left to the {e:%d %b} expiry, inside the entry window ({span}). "
                                                      f"The back-test counts an entry on any such session (at the close), one trade an expiry." +
                                                      (f" The conditions first passed on {earlier:%a %d %b}; the back-test's “By entry day” table shows how later entries did."
                                                       if earlier is not None else ""))
    elif first_day:
        out.update(verdict="ENTER", tone="yes", reason=f"Today is the first session with {p.entry_dte} or fewer days to the {e:%d %b} expiry, which is when the back-test entered (at the close).")
    else:
        out.update(verdict="LATE", tone="wait", reason=f"The window for the {e:%d %b} expiry opened before today ({dte} days are left). This rule has no entry window, so the "
                                                       f"back-test entered on the first day only and an entry now is not the trade that was tested.")
    return out


def _earlier_pass(p: Params, e: pd.Timestamp, today: pd.Timestamp):
    """The first stored session before today, inside the rule's entry window for expiry e, whose closing readings passed the rule's conditions
    (so the back-test would already have entered). None when there is none. A session whose readings are not stored yet counts as not passed."""
    pan = data.panel(p.symbol)
    pan = pan[(pan.expiry == e) & (pan.date < today)]
    vix = data.vix()
    cond = data.conds(p.symbol)
    ch, lot = data.chains(p.symbol) if p.prem_min else ({}, None)
    for r in pan.sort_values("date").itertuples():
        if not p.entry_last <= (e - r.date).days <= p.entry_dte:
            continue
        c = cond.loc[r.date] if r.date in cond.index else None
        prem = None
        if p.prem_min and e in ch.get(r.date, {}) and np.isfinite(r.fwd):          # that close's premium, from the stored chain
            cp, strike, px = ch[r.date][e][:3]
            legs = engine.build(cp, strike, px, engine.legs_of(p), r.fwd, (e - r.date).days / 365)
            prem = -engine.risk(legs)["net"] * (lot or 1) if legs else None
        ok = engine.passes(p, vix.get(r.date, np.nan), 100 * r.iv_rank, *(((c.trend, c.rich, c.vix_chg)) if c is not None else (np.nan,) * 3), prem)
        if ok:
            return r.date
    return None


def exit_rules(p: Params, base: float, lot: float, expiry: pd.Timestamp) -> list[str]:
    out = []
    if p.stop_pct:
        out.append(f"Stop: close everything when the loss reaches ₹{p.stop_pct / 100 * base * lot:,.0f} a lot ({p.stop_pct:g}% of the premium).")
    if p.target_pct:
        out.append(f"Target: close everything when the profit reaches ₹{p.target_pct / 100 * base * lot:,.0f} a lot ({p.target_pct:g}% of the premium).")
    if p.exit_dte:
        out.append(f"Time: close on {expiry - pd.Timedelta(days=p.exit_dte):%a %d %b} ({p.exit_dte} days before expiry) if neither has happened.")
    else:
        out.append(f"Otherwise hold to expiry on {expiry:%a %d %b}.")
    if not p.stop_pct and not p.target_pct:
        out.insert(0, "No stop or target is set: the tested rule only waits for expiry or the time exit.")
    return out


# ------------------------------------------------------------------------------------------------------------------------ the watchlist
def watchlist() -> list[dict]:
    return data.read_json(data.WATCH, [])


def watch_add(p: Params, note: str = "") -> None:
    w = watchlist()
    if not any(x["params"] == p.as_dict() for x in w):
        w.append(dict(id=uuid.uuid4().hex[:8], params=p.as_dict(), added_at=now_ist().strftime("%Y-%m-%d %H:%M"), alerted={}, note=note))
        data.write_json(data.WATCH, w)


def watch_drop(watch_id: str) -> None:
    data.write_json(data.WATCH, [x for x in watchlist() if x["id"] != watch_id])


_record_memo: dict = {}


def record(p: Params) -> dict | None:
    """This exact rule's back-test, summarised for a judgement at a glance. Kept until the stored chains change."""
    key = (tuple(sorted(p.as_dict().items())), data._mtime(data.PANEL))
    if key not in _record_memo:
        if len(_record_memo) > 200:
            _record_memo.clear()
        r = engine.backtest(p)
        s = r.get("stats")
        if not s:
            _record_memo[key] = dict(n=0, n_all=r.get("n_all", 0))
        else:
            lot = r["lot"] or 1
            yrs = r["by_year"]
            last = r["taken"].tail(5)
            _record_memo[key] = dict(
                n=s["n"], entries=s["entries"], by_day=r.get("by_day"), n_all=r["n_all"], win=s["win"], avg_rs=s["avg_rs"], total_rs=s["total_rs"], per_year_rs=s["per_year_rs"], worst_rs=s["worst_rs"],
                dd_rs=s["dd_rs"], avg_win_rs=s["avg_win"] * lot, avg_loss_rs=s["avg_loss"] * lot, pf=s["pf"], days=s["days"], why=s["why"],
                yrs_pos=sum(1 for y in yrs if y["total_rs"] > 0), yrs=len(yrs), since=r["sessions"][0], thin=s["n"] < 30,
                last=[dict(entry=t.entry, pnl_rs=t.pnl * lot, why=t.why) for t in last.itertuples()],
                losses_to_wipe=(-s["worst_rs"] / (s["avg_win"] * lot)) if s["avg_win"] > 0 and s["worst_rs"] < 0 else None)
    return _record_memo[key]


def criteria(p: Params, chk: dict) -> list[dict]:
    """Every entry condition of the rule beside today's reading: the timing window, then each market condition (set or not)."""
    out = []
    dte = chk.get("dte")
    w = chk.get("window")
    if p.entry_last:
        rule = f"any session with {p.entry_dte} to {p.entry_last} days to expiry on which every condition passes" + (f"; leave at {p.exit_dte}" if p.exit_dte else "")
        if dte is None:
            out.append(dict(name="Entry window", rule=rule, now="no expiry is inside the window yet", ok=False))
        else:
            now = f"{dte} days to {chk['expiry']:%d %b}"
            if w and w["closed"]:
                now += ": the window has closed"
            elif w and w["earlier"] is not None:
                now += f": inside the window, open until {w['until']:%a %d %b} (the conditions first passed on {w['earlier']:%d %b})"
            elif w:
                now += f": inside the window, open until {w['until']:%a %d %b}"
            out.append(dict(name="Entry window", rule=rule, now=now, ok=bool(w) and not w["closed"]))
    elif dte is not None:
        first = chk.get("first_day")
        out.append(dict(name="Entry day", rule=f"the first session with {p.entry_dte} or fewer days to expiry" + (f"; leave at {p.exit_dte}" if p.exit_dte else ""),
                        now=f"{dte} days to {chk['expiry']:%d %b}" + ("" if first or first is None else ": the window opened earlier, so this is late"), ok=first))
    else:
        out.append(dict(name="Entry day", rule=f"the first session with {p.entry_dte} or fewer days to expiry", now="no expiry is inside the window yet", ok=False))
    for g in chk["gates"]:
        out.append(dict(name=g["name"], rule=g["rule"], now=f"{g['value']} ({g['note']})", ok=g["ok"]))
    if p.prem_min and not any(g["name"] == "Premium collected" for g in chk["gates"]):
        out.append(dict(name="Premium collected", rule=f"at least ₹{p.prem_min:,.0f} a lot", now="no live prices for the rule's expiry yet", ok=None))
    return out


CAPITAL = 500000            # what the user set aside for options (5 Dec 2026); the cards show a loss as a share of it
CALLS = {"ENTER": ("ENTER TODAY", "Every check passes. This is the day the tested rule enters."),
         "LATE": ("TOO LATE", "This rule enters on one day only, and that day has passed. Wait for the next expiry."),
         "WAIT": ("WAIT", "No expiry is inside this rule's entry days yet."),
         "NO ENTRY": ("NOT TODAY", "A condition of the rule fails right now."),
         "REFRESH": ("REFRESH PRICES", "The checks pass, but the prices are old."),
         "MARKET CLOSED": ("MARKET CLOSED", "The checks pass on the last prices; look again when the market opens."),
         "NO DATA": ("NO PRICES", "There are no live prices for this rule yet.")}


def _inr(x: float) -> str:
    """Rupees with Indian digit grouping."""
    n = f"{abs(round(x)):d}"
    head, tail = n[:-3], n[-3:]
    while len(head) > 2:
        tail = head[-2:] + "," + tail
        head = head[:-2]
    return ("−" if x < 0 else "") + "₹" + (head + "," + tail if head else tail)


def _zones(legs: list[dict], f: float) -> str | None:
    """Where the price must end for the trade to make money, in words, from its payoff at expiry. None when a leg outlives the expiry."""
    if not legs or not f or any(x["far"] for x in legs):
        return None

    def pnl(v):
        t = 0.0
        for x in legs:
            if x["side"] == "F":
                t += x["sign"] * (v - x["strike"])
            else:
                t += x["sign"] * (max(v - x["strike"], 0.0) if x["side"] == "C" else max(x["strike"] - v, 0.0)) - x["sign"] * x["px"]
        return t

    ks = sorted({x["strike"] for x in legs})
    grid = np.unique(np.concatenate([np.linspace(0.5 * f, 1.5 * f, 4001), ks]))
    win = np.array([pnl(v) > 0 for v in grid])
    if win.all():
        return "at any price inside half to one and a half times today's"
    if not win.any():
        return None
    edges = np.flatnonzero(win[1:] != win[:-1])
    cuts = [float(grid[i + 1] if win[i + 1] else grid[i]) for i in edges]

    def at(v):
        return f"{v:,.0f} ({100 * (v / f - 1):+.1f}% from now)"

    parts, start = [], (None if win[0] else "x")
    lo = None
    it = iter(cuts)
    state = bool(win[0])
    for c in cuts:
        if state:                                            # a winning zone ends here
            parts.append(f"below {at(c)}" if lo is None else f"between {at(lo)} and {at(c)}")
        else:
            lo = c
        state = not state
    if state:
        parts.append(f"above {at(lo)}")
    return " or ".join(parts)


def plain(p: Params, chk: dict, rec: dict | None) -> dict:
    """The card in plain words: the call, what to do, when it wins, the most it makes and loses, and what the past says."""
    call, why = CALLS.get(chk["verdict"], (chk["verdict"], ""))
    w = chk.get("window")
    if chk["verdict"] == "ENTER" and w:
        why = (f"Every check passes and the entry days are open until {w['until']:%d %b}. Any such day counts as an entry in the past results." +
               (f" The checks first passed on {w['earlier']:%d %b}; entering later has paid a little less in the past." if w.get("earlier") is not None else ""))
    out = dict(call=call, why=why, steps=[], wins_if=None, gain=None, loss=None, loss_note=None, past=None, past_tone="", past_tag=None)
    lot = chk.get("lot")
    if chk.get("legs"):
        kind = {"C": "call", "P": "put", "F": "future"}
        for x in chk["legs"]:
            n = abs(x["sign"])
            out["steps"].append(f"{'Buy' if x['sign'] > 0 else 'Sell'} {n} lot{'s' if n != 1 else ''} of the {x['strike']:,.0f} {kind[x['side']]}"
                                f"{' (next expiry)' if x['far'] else ''} at about ₹{x['px']:,.2f}" + (f", {'paying' if x['sign'] > 0 else 'receiving'} {_inr(abs(x['cash']) * n)}" if x["side"] != "F" else ""))
        z = _zones(chk["legs"], chk.get("fwd"))
        out["wins_if"] = f"{p.symbol} ends {z} on {chk['expiry']:%d %b}." if z else None
        mg, ml = chk.get("max_gain_rs"), chk.get("max_loss_rs")
        out["gain"] = _inr(mg) if mg is not None else "No fixed limit"
        if ml is not None:
            out["loss"] = _inr(ml)
            out["loss_note"] = f"{100 * ml / CAPITAL:.0f}% of your ₹5 lakh, for one lot"
        else:
            out["loss"] = "No limit"
            out["loss_note"] = (f"the worst past trade lost {_inr(-rec['worst_rs'])} ({100 * -rec['worst_rs'] / CAPITAL:.0f}% of your ₹5 lakh)"
                                if rec and rec.get("n") and rec["worst_rs"] < 0 else "a big move against you keeps costing more")
    if rec and rec.get("n"):
        n = rec["n"]
        wins = round(n * rec["win"] / 100)
        out["past"] = [f"Tried {n} times since {rec['since']:%b %Y}: it won {wins} and lost {n - wins}." +
                       (f" Each try is one expiry, averaged over its entry days ({rec['entries']} in all)." if rec.get("entries", n) > n else ""),
                       f"A win made {_inr(rec['avg_win_rs'])} on average; a loss cost {_inr(-rec['avg_loss_rs'])}.",
                       f"After all wins and losses it {'made' if rec['avg_rs'] > 0 else 'lost'} {_inr(abs(rec['avg_rs']))} a trade, about {_inr(abs(rec['per_year_rs']))} a year.",
                       f"The worst single trade lost {_inr(-rec['worst_rs'])}; the worst losing stretch was {_inr(-rec['dd_rs'])}.",
                       f"It made money in {rec['yrs_pos']} of {rec['yrs']} years."]
        if rec["thin"]:
            out["past_tag"], out["past_tone"] = "TOO FEW TRADES TO JUDGE", "wait"
        elif rec["avg_rs"] <= 0:
            out["past_tag"], out["past_tone"] = "LOST MONEY IN THE PAST", "no"
        elif rec["yrs_pos"] < 0.6 * rec["yrs"]:
            out["past_tag"], out["past_tone"] = "MADE MONEY, BUT NOT IN MOST YEARS", "wait"
        else:
            out["past_tag"], out["past_tone"] = "MADE MONEY IN THE PAST", "yes"
    return out


def watch() -> list[dict]:
    """Each watched rule with everything a decision needs: the call, its entry criteria against today, the trade it would put on now with
    its risk and reward, the exit plan in rupees, and the rule's own back-test record."""
    rows = []
    for w in watchlist():
        p = Params(**{k: v for k, v in w["params"].items() if k in Params.__dataclass_fields__}).clean()
        chk = check_entry(p)
        row = dict(w=w, p=p, name=engine.STRATEGIES[p.strategy][0].split(" (")[0], chk=chk, criteria=criteria(p, chk), rec=None,
                   qs="&".join(f"{k}={v}" for k, v in p.as_dict().items()))
        try:
            row["rec"] = record(p)
        except (FileNotFoundError, KeyError, ValueError):
            pass
        if chk.get("legs"):
            ml, mg, lot = chk.get("max_loss_rs"), chk.get("max_gain_rs"), chk["lot"]
            row["rr"] = (mg / ml) if ml and mg else None                                  # rupees made at best for each rupee risked
            need = (ml / (ml + mg)) if ml and mg else None                                   # the win rate at which max gain and max loss cancel
            row["need_win"] = 100 * need if need is not None else None
            f = chk["fwd"]
            row["room"] = [dict(at=b, pct=100 * (b / f - 1)) for b in sorted({round(b, 1) for b in chk.get("breakevens") or []})] if f else []
            row["stop_rs"] = p.stop_pct / 100 * chk["base"] * lot if p.stop_pct else None
            row["target_rs"] = p.target_pct / 100 * chk["base"] * lot if p.target_pct else None
            row["legs_text"] = " / ".join(f"{'Buy' if x['sign'] > 0 else 'Sell'}{' ' + str(abs(x['sign'])) if abs(x['sign']) != 1 else ''} "
                                          f"{x['strike']:g} {'future' if x['side'] == 'F' else ('call' if x['side'] == 'C' else 'put')} at {x['px']:g}"
                                          for x in chk["legs"])
        row["plain"] = plain(p, chk, row["rec"])
        rows.append(row)
    order = {"ENTER": 0, "REFRESH": 1, "MARKET CLOSED": 2, "LATE": 3, "WAIT": 4, "NO ENTRY": 5, "NO DATA": 6}
    return sorted(rows, key=lambda r: order.get(r["chk"]["verdict"], 9))


# ------------------------------------------------------------------------------------------------------------------------ trades marked as taken
def trades() -> list[dict]:
    return data.read_json(data.TRADES, [])


def take(p: Params, chk: dict, lots: int) -> None:
    """Record the checked entry as taken, at the prices shown."""
    t = trades()
    t.append(dict(id=uuid.uuid4().hex[:8], symbol=p.symbol, strategy=p.strategy, params=p.as_dict(), expiry=chk["expiry"].strftime("%Y-%m-%d"),
                  legs=[[x["side"], x["strike"], 0.0 if x["side"] == "F" else x["px"], x["sign"], int(x["far"])] for x in chk["legs"]],
                  far_expiry=chk["far_expiry"].strftime("%Y-%m-%d") if chk.get("far_expiry") is not None else None, base=chk["base"],
                  lot=chk["lot"], lots=max(int(lots), 1), net=chk["net"], taken_at=now_ist().strftime("%Y-%m-%d %H:%M"),
                  conds_at={c["key"]: dict(band=c["band"], text=c["text"]) for c in conditions(p.symbol)}))
    data.write_json(data.TRADES, t)


def take_position(p: Params, legs: list[dict]) -> None:
    """Track real option positions read from 5paisa (one underlying and expiry) as one open trade, under the stop, target and time exit on the
    form. Quantities are whole lots; prices are the account's average prices."""
    if not legs:
        return
    sym, exp = legs[0]["symbol"], legs[0]["expiry"]
    out = [[x["side"], x["strike"], x["avg"], int(round(x["lots"])), 0] for x in legs if round(x["lots"])]
    net = sum(y[3] * y[2] for y in out)
    sold = sum(-y[3] * y[2] for y in out if y[3] < 0)
    t = trades()
    t.append(dict(id=uuid.uuid4().hex[:8], symbol=sym, strategy="custom", params=dict(p.as_dict(), symbol=sym), expiry=exp, legs=out, far_expiry=None,
                  base=abs(net) if abs(net) > 0.05 * max(sold, 1e-9) else sold, lot=legs[0]["lot"], lots=1, net=net, src="5paisa",
                  taken_at=now_ist().strftime("%Y-%m-%d %H:%M"), conds_at={c["key"]: dict(band=c["band"], text=c["text"]) for c in conditions(sym)}))
    data.write_json(data.TRADES, t)


def drop(trade_id: str) -> None:
    data.write_json(data.TRADES, [x for x in trades() if x["id"] != trade_id])


def _rule_ok(p: Params, c: dict) -> bool | None:
    """Does today's reading still pass the trade's own rule on this condition? None when the trade set no rule on it."""
    k, v = c["key"], c["value"]
    if k == "vix" and (p.vix_min or p.vix_max):
        return v is not None and (not p.vix_min or v >= p.vix_min) and (not p.vix_max or v <= p.vix_max)
    if k == "ivr" and (p.ivr_min > 0 or p.ivr_max < 100):
        return v is not None and p.ivr_min <= v <= p.ivr_max
    if k in engine.CHOICE and getattr(p, engine.CHOICE[k]):
        return c["band"] == getattr(p, engine.CHOICE[k])
    return None


def since_entry(tr: dict, p: Params, snap_all: dict) -> dict:
    """What has changed in the market conditions since the trade was taken. The back-test never left a trade because a condition changed, so
    this is a warning beside the exit rules, not an exit rule."""
    was = tr.get("conds_at")
    now = conditions(tr["symbol"], snap_all)
    if not was or not now:
        return dict(known=False, changes=[], broken=False)
    changes = []
    for c in now:
        w = was.get(c["key"]) or {}
        ok = _rule_ok(p, c)
        if (w.get("band") and c["band"] and w["band"] != c["band"]) or ok is False:
            changes.append(dict(name=c["name"], was=w.get("band") or "—", was_text=w.get("text") or "—", now=c["band"] or "—", now_text=c["text"],
                                broken=ok is False))
    return dict(known=True, changes=changes, broken=any(x["broken"] for x in changes))


def check_trades() -> list[dict]:
    """Each open trade marked at the live chain, against its own stop, target and time exit."""
    snap_all = data.read_json(data.LIVE, {})
    today = pd.Timestamp(now_ist().date())
    out = []
    for tr in trades():
        p = Params(**tr["params"])
        e = pd.Timestamp(tr["expiry"])
        base, size = tr.get("base") or abs(tr["net"]), tr["lot"] * tr["lots"]
        row = dict(tr=tr, name=engine.STRATEGIES[tr["strategy"]][0].split(" (")[0] if tr["strategy"] in engine.STRATEGIES else "5paisa position", expiry=e, dte=(e - today).days, pnl=None, verdict="NO DATA", tone="off",
                   legs_text=" / ".join(engine.leg_text((*y[:4], 0.0, y[4] if len(y) > 4 else 0)) + ("" if y[0] == "F" else f" at {y[2]:g}")
                                        for y in tr["legs"]),
                   reason=f"No live chain is saved for {tr['symbol']} {tr['expiry']}.", exits=exit_rules(p, base, tr["lot"], e),
                   since=since_entry(tr, p, snap_all))
        ch = (snap_all.get(tr["symbol"]) or {}).get("chains", {}).get(tr["expiry"])
        if ch:
            cp, k, mid, quote = _arrays(ch["rows"])
            age = _age_min(ch.get("at"))
            fch = (snap_all.get(tr["symbol"]) or {}).get("chains", {}).get(tr.get("far_expiry") or "")
            fquote = _arrays(fch["rows"])[3] if fch else {}
            try:
                close = []
                for x in tr["legs"]:
                    if x[0] == "F":                          # the future's value now: the chain's forward less the price it was bought at
                        fwd = engine.forward(cp, k, mid)
                        if not np.isfinite(fwd):
                            raise KeyError("forward")
                        close.append(float(fwd) - float(x[1]))
                    else:
                        close.append((fquote if len(x) > 4 and x[4] else quote)[(x[0], float(x[1]))]["ask" if x[3] < 0 else "bid"])
            except KeyError:
                row["reason"] = ("The saved chain no longer covers every strike of this trade. Press Refresh live data.")
                out.append(row)
                continue
            pnl = sum(x[3] * (c - x[2]) for x, c in zip(tr["legs"], close))
            row.update(pnl=pnl, pnl_rs=pnl * size, age_text=_age_text(age), stale=(age is None or age > STALE_MIN))
            if p.stop_pct and pnl <= -p.stop_pct / 100 * base:
                row.update(verdict="EXIT", tone="no", reason=f"The stop is hit: the loss is {100 * -pnl / base:.0f}% of the premium (stop {p.stop_pct:g}%).")
            elif p.target_pct and pnl >= p.target_pct / 100 * base:
                row.update(verdict="EXIT", tone="yes", reason=f"The target is hit: the profit is {100 * pnl / base:.0f}% of the premium (target {p.target_pct:g}%).")
            elif row["dte"] <= p.exit_dte:
                row.update(verdict="EXIT", tone="wait", reason=f"The time exit is due: {row['dte']} days are left and the rule leaves at {p.exit_dte}.")
            elif row["dte"] <= 0:
                row.update(verdict="EXPIRY", tone="wait", reason="Expiry day: the rule lets it settle.")
            else:
                row.update(verdict="HOLD", tone="hold", reason=f"Result so far is {100 * pnl / base:+.0f}% of the premium; no exit rule is met.")
            if row["stale"]:
                row["reason"] += f" Prices are from {row['age_text']}."
        out.append(row)
    return out
