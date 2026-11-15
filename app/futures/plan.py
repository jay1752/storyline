"""A stock's plan, the live check of its triggers, the standard futures gates, and sizing.

The plan is the user's own (typed, or imported from an agent run): levels on the price chart, triggers to wait for, the exits, and a note on size.
Nothing here places an order; fills are logged by hand on the stock's page. Triggers marked with a check type are tested against the stored days
each time the page is built; a trigger with no check ("manual") is shown for the user to judge.
"""
import json
import math
import re
from datetime import date, datetime, timedelta

from app.futures import derive, store

STATUSES = {"waiting": ("Waiting", "acc"), "check": ("Check tonight", "acc"), "blocked": ("Blocked", "neg"), "hold": ("Hold", "neu"), "none": ("No plan yet", "dash")}
LEVEL_KINDS = ("buy", "stop", "target", "confirm", "note")
LEVEL_NAMES = {"buy": "Buy", "stop": "Stop", "target": "Target", "confirm": "Confirm above", "note": "Note"}
CHECKS = {
    "close_above": "last close above a price", "close_below": "last close below a price", "delivery_x_ge": "delivered shares at least N× normal on the last day",
    "delivery_pct_ge": "delivery % at least N on the last day", "oi_rising": "all-month open interest higher than 10 sessions ago",
    "day_type": "the last day's type is LB, SC, SB or LU", "score_ge": "money-flow score at least N", "mwpl_lt": "position-limit use under N%",
    "not_banned": "not in NSE's F&O ban", "manual": "judged by hand",
}
BUDGET_DEFAULT = 500000        # the user said they plan ₹5L in futures (2026-11-05); editable on the list page
MARGIN_NOTE = "Margin for stock futures is roughly 15–25% of the contract value (an estimate; check the broker's calculator)."


# ------------------------------------------------------------------------------------------------------------------------ storage
def get_plan(conn, symbol: str) -> dict:
    r = conn.execute("SELECT * FROM plan WHERE symbol = ?", (symbol,)).fetchone()
    p = dict(r) if r else dict(symbol=symbol, status="none", headline=None, summary=None, contract=None, lots=None, risk_note=None, exits=None, sizing=None, source=None, updated_at=None)
    p["levels"] = _loads(p.pop("levels_json", None))
    p["triggers"] = _loads(p.pop("triggers_json", None))
    p["exists"] = bool(r)
    return p


def _loads(s):
    try:
        v = json.loads(s) if s else []
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def save_plan(conn, symbol: str, f: dict) -> None:
    """Store a plan from form fields. `levels` and `triggers` arrive as text, one per line (see parse_levels / parse_triggers)."""
    status = f.get("status") if f.get("status") in STATUSES else "waiting"
    levels, triggers = parse_levels(f.get("levels", "")), parse_triggers(f.get("triggers", ""))
    lots = f.get("lots")
    conn.execute(
        "INSERT INTO plan (symbol, status, headline, summary, contract, lots, risk_note, levels_json, triggers_json, exits, sizing, source, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET status=excluded.status, headline=excluded.headline, summary=excluded.summary, "
        "contract=excluded.contract, lots=excluded.lots, risk_note=excluded.risk_note, levels_json=excluded.levels_json, triggers_json=excluded.triggers_json, "
        "exits=excluded.exits, sizing=excluded.sizing, source=excluded.source, updated_at=excluded.updated_at",
        (symbol, status, (f.get("headline") or "").strip()[:160] or None, (f.get("summary") or "").strip() or None, (f.get("contract") or "").strip()[:20] or None,
         int(lots) if str(lots or "").strip().isdigit() else None, (f.get("risk_note") or "").strip()[:200] or None, json.dumps(levels), json.dumps(triggers),
         (f.get("exits") or "").strip() or None, (f.get("sizing") or "").strip() or None, (f.get("source") or "edited by hand")[:80],
         datetime.utcnow().isoformat(timespec="seconds") + "Z"))
    conn.commit()


def parse_levels(text: str) -> list[dict]:
    """One level per line: `buy 903 Dip buy 1` / `stop 849 Stop on the dip route` / `target 946.62 Take a third` / `confirm 950 Close above`. A trailing
    `@route` ties a buy to the stop of the same route, for plans with more than one way in (`buy 903 Dip buy @dip` and `stop 849 Stop @dip`)."""
    out = []
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or parts[0].lower() not in LEVEL_KINDS:
            continue
        try:
            price = float(parts[1].replace(",", ""))
        except ValueError:
            continue
        label, route = (parts[2].strip() if len(parts) > 2 else ""), ""
        m = re.search(r"\s@(\w+)\s*$", " " + label)
        if m:
            route, label = m.group(1), (" " + label)[:m.start()].strip()
        out.append(dict(kind=parts[0].lower(), price=price, label=label or LEVEL_NAMES[parts[0].lower()], route=route))
    return out


def levels_text(levels: list[dict]) -> str:
    return "\n".join(f"{x['kind']} {x['price']:g} {x.get('label', '')}".rstrip() + (f" @{x['route']}" if x.get("route") else "") for x in levels)


def parse_triggers(text: str) -> list[dict]:
    """One trigger per line: `<check> <value or -> <wording>`, for example `close_above 950 Close above 950 on the retest` or `manual - Read the 7 PM files first`."""
    out = []
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or parts[0].lower() not in CHECKS:
            continue
        kind, raw = parts[0].lower(), parts[1]
        value = None
        if raw != "-":
            try:
                value = float(raw.replace(",", "")) if kind != "day_type" else raw.upper()
            except ValueError:
                continue
        out.append(dict(label=(parts[2].strip() if len(parts) > 2 else CHECKS[kind]), check=dict(type=kind, value=value)))
    return out


def triggers_text(triggers: list[dict]) -> str:
    return "\n".join(f"{t['check']['type']} {'-' if t['check'].get('value') is None else (t['check']['value'] if isinstance(t['check']['value'], str) else format(t['check']['value'], 'g'))} {t['label']}"
                     for t in triggers)


# ------------------------------------------------------------------------------------------------------------------------ live checks
def evaluate(triggers: list[dict], D: dict, S: dict, G: dict) -> list[dict]:
    """Each trigger with its state ('met', 'not_yet' or 'manual') and a sentence of live numbers."""
    last = D["c"][-1] if D else None
    out = []
    for t in triggers:
        ck, v = t["check"]["type"], t["check"].get("value")
        state, detail = "manual", ""
        if ck == "close_above" and last is not None and v is not None:
            state, detail = ("met" if last > v else "not_yet"), f"Last close {last:,.2f} ({derive.sg(derive.pct(last, v), 1)}% vs {v:,g})."
        elif ck == "close_below" and last is not None and v is not None:
            state, detail = ("met" if last < v else "not_yet"), f"Last close {last:,.2f} ({derive.sg(derive.pct(last, v), 1)}% vs {v:,g})."
        elif ck == "delivery_x_ge" and D and D["base"]["dq"] and v is not None:
            x = D["dq"][-1] / D["base"]["dq"]
            state, detail = ("met" if x >= v else "not_yet"), f"Last day delivered {x:.2f}× normal."
        elif ck == "delivery_pct_ge" and D and D["dp"][-1] is not None and v is not None:
            state, detail = ("met" if D["dp"][-1] >= v else "not_yet"), f"Last day's delivery was {D['dp'][-1]:.1f}%."
        elif ck == "oi_rising" and D and S and S.get("oi_chg_pct") is not None:
            state, detail = ("met" if S["oi_chg_pct"] > 0 else "not_yet"), f"All-month OI {derive.sg(S['oi_chg_pct'], 1)}% over the window; last day {derive.sg(D['doi'][-1], 0)} lots ({D['cls'][-1] or '—'})."
        elif ck == "day_type" and D and v:
            state, detail = ("met" if D["cls"][-1] == v else "not_yet"), f"Last day was {D['cls'][-1] or 'untyped'}."
        elif ck == "score_ge" and S and S.get("score") is not None and v is not None:
            state, detail = ("met" if S["score"] >= v else "not_yet"), f"Money-flow score {S['score']:+d}."
        elif ck == "mwpl_lt" and G.get("mwpl") is not None and v is not None:
            state, detail = ("met" if G["mwpl"] < v else "not_yet"), f"Position-limit use {G['mwpl']:.1f}%."
        elif ck == "not_banned":
            state, detail = ("met" if not G.get("banned") else "not_yet"), ("Checked against NSE's latest ban file." if G.get("ban_known") else "No ban file stored yet.")
        out.append(dict(label=t["label"], state=state, detail=detail, type=ck))
    return out


def sessions_between(start: str, end: str, holidays: set[str]) -> int:
    """Weekdays after `start` up to and including `end`, less exchange holidays: the sessions between two dates."""
    a, b, n = date.fromisoformat(start), date.fromisoformat(end), 0
    while a < b:
        a += timedelta(days=1)
        if a.weekday() < 5 and a.isoformat() not in holidays:
            n += 1
    return n


def standard_gates(conn, symbol: str, D: dict, G: dict) -> list[dict]:
    """The futures check's gates for any stock: results, position limit, ban, regime, contract month. state: met | blocked | watch | unknown."""
    last = D["last"]
    hols = {r["date"] for r in conn.execute("SELECT date FROM calendar WHERE kind = 'Holiday'")}
    out = []
    nr = G.get("next_results")
    if nr:
        n = sessions_between(last, nr, hols)
        out.append(dict(label="No results within 5 sessions", state="met" if n > 5 else "blocked",
                        detail=f"Next results {derive.d_label(nr)}, {n} session{'s' if n != 1 else ''} away." + ("" if n > 5 else " No new position until they are out.")))
    else:
        out.append(dict(label="No results within 5 sessions", state="met", detail="No results meeting filed for the coming weeks."))
    mw = G.get("mwpl")
    out.append(dict(label="Position limit (MWPL) under 85%", state="unknown" if mw is None else ("met" if mw < 85 else "blocked"),
                    detail="No position-limit file stored for this stock yet." if mw is None else f"{mw:.1f}% at the {derive.d_label(G['mwpl_date'])} close; ban risk starts near 90%."))
    out.append(dict(label="Not on NSE's F&O ban list", state="unknown" if not G.get("ban_known") else ("blocked" if G.get("banned") else "met"),
                    detail="No ban file stored yet." if not G.get("ban_known") else f"Checked against the list for {derive.d_label(G['ban_day'])}."))
    nd = derive.nifty_daily(conn, last)
    if len(nd) >= 200:
        dma = sum(c for _, c in nd[-200:]) / 200
        close = nd[-1][1]
        out.append(dict(label="Regime: Nifty against its 200-day average", state="met" if close > dma else "watch",
                        detail=f"Nifty {close:,.0f} against {dma:,.0f} ({derive.sg(derive.pct(close, dma), 1)}%). " + ("Full size is allowed once the weekly close holds above it." if close > dma else "Half size while the weekly close is below it.")))
    exps = sorted(v["exp"] for v in D["contracts"].values() if v["exp"] >= last)
    if exps:
        days = (date.fromisoformat(exps[0]) - date.fromisoformat(last)).days
        out.append(dict(label="Contract month", state="met" if days >= 25 else "watch",
                        detail=f"The near month expires {derive.d_label(exps[0])}, {days} days after the last close." + ("" if days >= 25 else " Under 25 days: the plan should use the next month, if it is liquid enough.")))
    return out


# ------------------------------------------------------------------------------------------------------------------------ sizing
def settings(conn) -> dict:
    budget = store.get_setting(conn, "budget")
    max_loss = store.get_setting(conn, "max_loss")
    return dict(budget=float(budget) if budget else BUDGET_DEFAULT, max_loss=float(max_loss) if max_loss else None, budget_set=bool(budget))


def risk_per_lot(levels: list[dict], lot: int) -> dict | None:
    """What one lot loses between each buy level and its stop: {min, max, entries: [(label, price, rupees, stop)]}. A buy is measured against the lowest
    stop of its own route, or against the plan's un-routed stop when its route has none."""
    if not lot:
        return None
    by: dict[str, list[dict]] = {}
    for x in levels:
        by.setdefault(x.get("route") or "", []).append(x)
    default = [x["price"] for x in by.get("", []) if x["kind"] == "stop"]
    rows = []
    for route, xs in by.items():
        stops = [x["price"] for x in xs if x["kind"] == "stop"] or default
        if not stops:
            continue
        stop = min(stops)
        rows += [(x["label"], x["price"], max(x["price"] - stop, 0) * lot, stop) for x in xs if x["kind"] == "buy"]
    if not rows:
        return None
    vals = [r[2] for r in rows]
    return dict(min=min(vals), max=max(vals), entries=rows)


def lots_for(max_loss: float | None, per_lot: float | None) -> int | None:
    return None if not max_loss or not per_lot else math.floor(max_loss / per_lot)


def inr(x: float | None) -> str:
    """Indian digit grouping: 1234567 -> ₹12,34,567."""
    if x is None:
        return "—"
    n = int(round(x))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("−" if n < 0 else "") + "₹" + s
