"""Sector rotation tab (the redesign of Sector money flow): a simple view of where each sector is in its run, the full board as a second view,
and a layered drill-down. Numbers come from sector_calc.build (today's readings) and sector_bt.load (runs, phases, triggers, back-test cards)."""
from __future__ import annotations

import html
import json
import os
from urllib.parse import urlencode

from app.futures import derive, sector_bt, sector_calc, sector_views

THEMES = {"Nifty India Defence", "Nifty India Railways PSU", "Nifty Capital Markets", "Nifty EV & New Age Automotive", "Nifty India Digital", "Nifty PSE",
          "Nifty India Manufacturing", "Nifty Infrastructure", "Nifty India Consumption"}
PHASES = [("leading", "Leading", "Money in", "A run ahead of the market, more than 40 sessions old"),
          ("starting", "Starting", "Young run", "A run ahead of the market, 40 sessions old or less"),
          ("falling", "Falling", "Money out", "A run behind the market, still at or near its low"),
          ("turning", "Trying to turn", "Watch", "Behind the market, but 2.5% or more off its low")]
ORDER = {"leading": 0, "starting": 1, "turning": 2, "falling": 3}
PER_COL = 4


def _day(iso: str | None, today: str) -> str:
    if not iso:
        return "—"
    return derive.d_label(iso, True)[4:] if iso[:4] != today[:4] else derive.d_short(iso)


def watch(b: dict) -> dict:
    """The one thing to watch for a sector: its exit trigger while it is in a run ahead, its entry trigger while it is behind."""
    run = b.get("run")
    if not b or not run:
        return dict(text="No run yet", tone="off", sub="")
    if b.get("why") == "short":
        return dict(text="History too short for a trigger", tone="off", sub="")
    t = b.get("exit") if run["dir"] == "up" else b.get("entry")
    verb = "Leave" if run["dir"] == "up" else "Enter"
    if not t:
        return dict(text=f"No {'exit' if run['dir'] == 'up' else 'entry'} trigger held", tone="off", sub="")
    st = t.get("status") or {}
    return dict(text=f"{verb}: {t['label'][0].lower()}{t['label'][1:]}".replace(" against the market", ""), sub=st.get("text", ""),
                tone=("hit" if st.get("hit") else "wait"), thin=t.get("thin"), prog=st.get("prog"))


def run_line(b: dict, today: str) -> dict:
    """The card's sentences for a sector's run."""
    run, typ = b.get("run"), b.get("typ") or {}
    if not run:
        return {}
    up = run["dir"] == "up"
    since = _day(run["since"], today)
    where = ("At its peak today." if run["at_extreme"] else f"{abs(run['off']):.1f}% off its peak.") if up else ("At its low today." if run["at_extreme"] else f"{run['off']:.1f}% off its low.")
    one = f"{'Ahead of' if up else 'Behind'} the market since {since}. {where}"
    t_days = typ.get("days") if up else typ.get("dn_days")
    two = f"{run['days']} sessions" + (f". A typical {'run' if up else 'fall'} lasts {int(t_days)}." if t_days else ".")
    age = min(1.0, run["days"] / t_days) if t_days else None
    return dict(one=one, two=two, age=age, since=since)


def verdict(r: dict, b: dict, tones: dict) -> str:
    run, typ = b.get("run"), b.get("typ") or {}
    if not run:
        return "Not enough history to place this sector in a run."
    s = []
    if run["dir"] == "up":
        ts, td = typ.get("size"), typ.get("days")
        if ts and td and (run["size"] >= 1.5 * ts or run["days"] >= 2 * td):
            s.append(f"Strong but old: this run is {run['size'] / ts:.1f} times the size and {run['days'] / td:.1f} times the length of a typical run here.")
        elif run["phase"] == "starting":
            s.append(f"A young run: {run['days']} sessions in" + (f", where a typical one lasts {int(td)}." if td else "."))
        else:
            s.append("A run of ordinary size and age so far.")
        if run.get("fading"):
            s.append(f"It has already given back {abs(run['off']):.1f}% from its peak; at 8% the run counts as over.")
        ex = b.get("exit")
        if ex:
            s.append("Its exit trigger has fired." if ex["status"]["hit"] else "Its exit trigger has not fired.")
        elif b.get("why") != "short":
            s.append("No exit trigger has held for this sector, so there is no tested way out.")
    else:
        s.append(f"Behind the market by {abs(run['now']):.1f}% since the run down began.")
        if run["phase"] == "turning":
            s.append(f"It has lifted {run['off']:.1f}% off its low; at 8% the fall counts as over.")
        en = b.get("entry")
        if en:
            s.append("Its entry trigger has fired." if en["status"]["hit"] else "Its entry trigger has not fired.")
        elif b.get("why") != "short":
            s.append("No entry trigger has held for this sector.")
    n_in, n_out = sum(1 for t in tones.values() if t == "in"), sum(1 for t in tones.values() if t == "out")
    if n_in or n_out:
        s.append(f"Money readings: {n_in} show money coming in, {n_out} going out.")
    return " ".join(s)


def tones(r: dict) -> dict:
    """Each money tile read on its own: money coming in, going out, or neither."""
    t = {}
    a = (r.get("breadth") or {}).get("a50")
    t["breadth"] = "in" if a is not None and a >= 55 else "out" if a is not None and a <= 40 else "flat"
    x = (r.get("turn") or {}).get("x")
    t["turn"] = "in" if x and x >= 1.1 else "out" if x and x <= 0.9 else "flat"
    d = r.get("deliv") or {}
    gap = (d.get("up") or 0) - (d.get("down") or 0)
    t["deliv"] = "in" if gap >= 10 else "out" if gap <= -10 else "flat"
    f = r.get("fut") or {}
    n = f.get("net_pct")
    t["fut"] = "in" if n is not None and n >= 1 else "out" if n is not None and n <= -1 else "flat"
    sc = r.get("score") or {}
    g = (sc.get("in_") or 0) - (sc.get("out") or 0)
    t["score"] = "in" if g >= 10 else "out" if g <= -10 else "flat"
    p = r.get("fpi") or {}
    t["fpi"] = "in" if (p.get("net") or 0) > 0 else "out" if (p.get("net") or 0) < 0 else "flat"
    return {k: v for k, v in t.items() if not (k == "fut" and not f) and not (k == "score" and not sc) and not (k == "fpi" and not p)}


def run_svg(b: dict, today: str, w: int = 900, h: int = 230) -> str:
    """The sector against the market since a little before its run began, with the lines that would end it."""
    line, run = b.get("line") or {}, b.get("run")
    pts = line.get("pts") or []
    if len(pts) < 5 or not run:
        return ""
    up = run["dir"] == "up"
    ext = line.get("extreme")
    end = ext * (0.92 if up else 1.08) if ext else None
    marks = [(end, "end", f"Run {'over' if up else 'reversed'}: 8% {'below the peak' if up else 'above the low'}")]
    if line.get("exit_at"):
        marks.append((line["exit_at"], "ex", f"Exit trigger: {b['exit']['p']}% below the peak"))
    vals = [p[1] for p in pts] + [m[0] for m in marks if m[0]]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad
    L, R, T, B = 8, 70, 12, 26
    X = lambda i: L + i / (len(pts) - 1) * (w - L - R)  # noqa: E731
    Y = lambda v: T + (hi - v) / (hi - lo) * (h - T - B)  # noqa: E731
    o = [f'<svg class="s2-run {"up" if up else "dn"}" viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(b.get("name", "Sector"))} against the Nifty 500 since {run["since"]}">']
    if lo < 100 < hi:
        o.append(f'<line x1="{L}" x2="{w - R}" y1="{Y(100):.1f}" y2="{Y(100):.1f}" class="s2-base"/><text x="{w - R + 6}" y="{Y(100) + 4:.1f}" class="s2-tk">run start</text>')
    for v, cls, lab in marks:
        if v:
            o.append(f'<line x1="{L}" x2="{w - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" class="s2-{cls}"/><text x="{L + 4}" y="{Y(v) + (13 if cls == "end" else -5):.1f}" class="s2-lb {cls}">{html.escape(lab)}</text>')
    si = next((i for i, p in enumerate(pts) if p[0] >= run["since"]), 0)
    o.append(f'<line x1="{X(si):.1f}" x2="{X(si):.1f}" y1="{T}" y2="{h - B}" class="s2-vl"/>')
    o.append('<polyline class="s2-ln" points="' + " ".join(f"{X(i):.1f},{Y(p[1]):.1f}" for i, p in enumerate(pts)) + '"/>')
    o.append(f'<circle class="s2-dot" cx="{X(len(pts) - 1):.1f}" cy="{Y(pts[-1][1]):.1f}" r="4.5"/><text x="{w - R + 6}" y="{Y(pts[-1][1]) + 4:.1f}" class="s2-tk b">{run["now"]:+.1f}%</text>')
    o.append(f'<text x="{L}" y="{h - 8}" class="s2-tk">{_day(pts[0][0], today)}</text><text x="{X(si):.1f}" y="{h - 8}" class="s2-tk" text-anchor="middle">{_day(run["since"], today)}</text>'
             f'<text x="{w - R}" y="{h - 8}" class="s2-tk" text-anchor="end">{_day(pts[-1][0], today)}</text></svg>')
    return "".join(o)


def _wrap(r: dict, G: dict, today: str) -> dict:
    b = G.get(r["key"]) or {}
    return dict(r=r, b=b, run=b.get("run"), typ=b.get("typ") or {}, w=watch(b), line=run_line(b, today), short=sector_views.short(r["name"]), t=tones(r))


def _card_rows(c: dict, side: str) -> list[dict]:
    """Three bars for a back-test card: the best trigger that held, the any-day rate, and the one people reach for first."""
    box = c.get("entry" if side == "in" else "exit") or {}
    rows = box.get("rows") or []
    if not rows:
        return []
    held = [r for r in rows if r.get("held")] or rows
    best = max(held, key=lambda r: r["rate"] or 0)
    other = next((r for r in rows if (r["kind"], r["p"]) == (("zz", 5) if side == "in" else ("ma", 50))), None)
    out = [dict(label=best["label"], rate=best["rate"], hi=True), dict(label="Any day" if side == "in" else "Any day while leading", rate=box.get("base"), hi=False)]
    if other and other is not best:
        out.append(dict(label=other["label"] + (" (the early guess)" if side == "in" else ""), rate=other["rate"], hi=False))
    return out


FUND_ROWS = ("Gold and silver funds", "Index funds", "Overseas funds")


def _holdings(user_id) -> tuple[list[dict], dict]:
    """The holdings to lay over the sectors: the combined broker snapshot (data/portfolio_holdings.json: 5paisa, INDmoney, Paytm Money) when it is
    there, else the signed-in user's tracked positions. One row per stock, brokers added together."""
    from app.db import DATA_DIR, get_users_conn
    path = os.path.join(str(DATA_DIR), "portfolio_holdings.json")
    if os.path.exists(path):
        with open(path) as f:
            snap = json.load(f)
        agg: dict[str, dict] = {}
        for h in snap.get("holdings") or []:
            if not h.get("qty"):
                continue
            a = agg.setdefault(h["symbol"], dict(symbol=h["symbol"], name=h.get("name") or h["symbol"], qty=0.0, cost=0.0, cost_qty=0.0, brokers=[],
                                                 fund=h.get("fund"), price=h.get("price"), sector=h.get("sector")))
            a["qty"] += h["qty"]
            if h.get("avg"):
                a["cost"] += h["avg"] * h["qty"]
                a["cost_qty"] += h["qty"]
            if h.get("broker") and h["broker"] not in a["brokers"]:
                a["brokers"].append(h["broker"])
        return list(agg.values()), dict(asof=snap.get("asof"), sources=snap.get("sources"), note=snap.get("note"), kind="brokers",
                                        brokers=sorted({b for a in agg.values() for b in a["brokers"]}))
    if not user_id:
        return [], {}
    with get_users_conn() as u:
        rows = u.execute("SELECT symbol, company_name, buy_price, quantity FROM tracked_positions WHERE user_id = ? AND status = 'active' "
                         "AND anchor_type = 'position' AND COALESCE(quantity, 0) > 0 AND symbol LIKE 'NSE:%'", (user_id,)).fetchall()
    return [dict(symbol=r["symbol"][4:], name=r["company_name"], qty=r["quantity"], cost=(r["buy_price"] or 0) * r["quantity"],
                 cost_qty=r["quantity"] if r["buy_price"] else 0, brokers=[], fund=None, price=None, sector=None) for r in rows], dict(kind="tracked", brokers=[])


def _stock_facts(conn, m, syms: list[str]) -> dict[str, dict]:
    """Per holding: returns, distance from its 50, 100 and 200-day simple averages, valuation and the last results. Prices come from the app's long
    daily history (market.db), else the tracker's own recent closes; fundamentals from the stock-research tables. All refreshed by the nightly jobs."""
    out: dict[str, dict] = {}
    for sym in syms:
        f: dict = {}
        closes = [r[0] for r in m.execute("SELECT close FROM (SELECT date, close FROM price_history WHERE symbol = ? AND close > 0 ORDER BY date DESC LIMIT 262) ORDER BY date", ("NSE:" + sym,))]
        if len(closes) < 60:
            closes = [r[0] for r in conn.execute("SELECT close FROM cash_day WHERE symbol = ? AND close > 0 ORDER BY date", (sym,))]
        if closes:
            last = closes[-1]
            jump = next((i for i in range(len(closes) - 1, 0, -1) if abs(closes[i] / closes[i - 1] - 1) > 0.4), None)   # a split or bonus left unadjusted
            use = closes[jump:] if jump else closes
            f["split"] = bool(jump)
            for k, n in (("m1", 21), ("m3", 63), ("m6", 126), ("y1", 252)):
                f[k] = (last / use[-n - 1] - 1) * 100 if len(use) > n else None
            for n in (50, 100, 200):
                f[f"d{n}"] = (last / (sum(use[-n:]) / n) - 1) * 100 if len(use) >= n else None
            hi = max(use)
            f["off_hi"] = (last / hi - 1) * 100
        sm = m.execute("SELECT roce, pe, pe_low, pe_high, last_q FROM stock_metrics WHERE symbol = ?", ("NSE:" + sym,)).fetchone()
        if sm:
            f.update(roce=sm["roce"], pe=sm["pe"], pe_low=sm["pe_low"], pe_high=sm["pe_high"], last_q=sm["last_q"])
        ann = [r[0] for r in m.execute("SELECT roce_pct FROM annual_data WHERE symbol = ? AND roce_pct IS NOT NULL ORDER BY period_end_date DESC LIMIT 3", ("NSE:" + sym,))]
        if ann:
            f["roce_avg"], f["roce_n"] = sum(ann) / len(ann), len(ann)
            f.setdefault("roce", None)
        q = [r[0] for r in m.execute("SELECT revenue_growth_pct FROM quarterly_data WHERE symbol = ? AND quarter_label NOT LIKE '%annual%' AND revenue_growth_pct IS NOT NULL "
                                     "ORDER BY period_end_date DESC LIMIT 5", ("NSE:" + sym,))]
        if q:
            f["sales_q"] = q[0]
            f["sales_avg"] = sum(q[1:]) / len(q[1:]) if len(q) > 1 else None
        out[sym] = f
    return out


def _read(f: dict, run: dict | None, sec_m1) -> dict:
    """One flag per holding: the stock's own trend set beside its sector's phase."""
    d50, d200, m1 = f.get("d50"), f.get("d200"), f.get("m1")
    if d50 is None:
        stock = None
    elif d50 > 0 and (d200 is None or d200 > 0) and (sec_m1 is None or m1 is None or m1 >= sec_m1):
        stock = "strong"
    elif d50 < 0 and (d200 is None or d200 < 0):
        stock = "weak"
    else:
        stock = "mixed"
    sector = None if not run else "strong" if run["dir"] == "up" and not run.get("fading") else "fading" if run["dir"] == "up" else run["phase"]
    if stock is None or sector is None:
        return dict(text="—", tone="off", rank=9)
    names = dict(strong="leading", fading="fading", turning="turning", falling="falling")
    tone = "pos" if stock == "strong" and sector == "strong" else "neg" if stock == "weak" and sector in ("falling", "fading") else "warn" if stock == "weak" or sector == "falling" else ""
    rank = dict(pos=0, warn=2, neg=3).get(tone, 1)
    return dict(text=f"{stock.capitalize()} stock, {names[sector]} sector", tone=tone, rank=rank)


def portfolio(conn, user_id, v: dict, G: dict, today: str) -> dict | None:
    """Holdings laid over the industries: how much of the money sits in each sector and where that sector is in its run. Prices are the last stored
    NSE close and sectors NSE's industry (the app's own sector name for a stock outside the Nifty 500), so both move with the nightly pull."""
    from app.db import get_market_conn
    pos, src = _holdings(user_id)
    if not pos:
        return None
    px_date = conn.execute("SELECT MAX(date) FROM cash_day").fetchone()[0]
    syms = [p["symbol"] for p in pos]
    marks = ",".join("?" * len(syms))
    px = {r["symbol"]: r["close"] for r in conn.execute(f"SELECT symbol, close FROM cash_day WHERE date = ? AND symbol IN ({marks})", (px_date, *syms))}
    ind = {r["symbol"]: r["industry"] for r in conn.execute(f"SELECT symbol, industry FROM sector_stock WHERE symbol IN ({marks})", syms)}
    with get_market_conn() as m:
        own = {r["symbol"][4:]: r["sector"] for r in m.execute(f"SELECT symbol, sector FROM stocks WHERE symbol IN ({marks})", ["NSE:" + x for x in syms])}
        facts = _stock_facts(conn, m, syms)
    scores = {r["symbol"]: r["score"] for r in conn.execute(f"SELECT symbol, score FROM score_day WHERE date = (SELECT MAX(date) FROM score_day) AND symbol IN ({marks})", syms)}
    board = {r["name"]: _wrap(r, G, today) for r in v["industries"]}
    mkt = {r["industry"]: r["w"] for r in conn.execute("SELECT industry, SUM(weight) w FROM sector_stock GROUP BY industry")}
    mkt_tot = sum(x for x in mkt.values() if x) or None

    rows, skipped = [], []
    for p in pos:
        sym = p["symbol"]
        close = px.get(sym) or p.get("price")
        if not close:
            skipped.append(sym)
            continue
        sector = p["fund"] or ind.get(sym) or next((x for x in (p.get("sector"), own.get(sym)) if x in board), None)
        val = close * p["qty"]
        pl = (close * p["cost_qty"] - p["cost"]) if p["cost_qty"] else None
        rows.append(dict(symbol=sym, name=p["name"], qty=p["qty"], value=val, pl=pl, cost=p["cost"] if p["cost_qty"] else None, sector=sector, fund=bool(p["fund"]),
                         in500=sym in ind, brokers=p["brokers"], close=close, f=facts.get(sym) or {}, score=scores.get(sym),
                         pl_pct=(pl / p["cost"] * 100) if pl is not None and p["cost"] else None))
    total = sum(r["value"] for r in rows)
    if not total:
        return None
    for r in rows:
        r["share"] = r["value"] / total * 100
    rows.sort(key=lambda r: -r["value"])
    for r in rows:
        x = board.get(r["sector"])
        sec_m1 = x["r"]["ret"].get("m1") if x else None
        r["x"], r["sec_m1"] = x, sec_m1
        r["vs_sec"] = (r["f"]["m1"] - sec_m1) if x and sec_m1 is not None and r["f"].get("m1") is not None else None
        r["read"] = _read(r["f"], (x or {}).get("run"), sec_m1) if not r["fund"] else dict(text="Fund", tone="off", rank=8)

    by: dict[str | None, list[dict]] = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r)
    sectors = []
    for name, rs in by.items():
        x = board.get(name)
        run = (x or {}).get("run")
        share = sum(r["share"] for r in rs)
        m_share = (mkt.get(name) or 0) / mkt_tot * 100 if x and mkt_tot else None
        flag = None
        if run and x["w"]["tone"] == "hit" and run["dir"] == "up":
            flag = "exit"
        elif run and run["phase"] == "falling":
            flag = "falling"
        elif run and run.get("fading"):
            flag = "fading"
        cost = sum(r["cost"] for r in rs if r["cost"] is not None)
        sectors.append(dict(name=name or "Not in a tracked sector", key=x["r"]["key"] if x else None, x=x, run=run, share=share, value=sum(r["value"] for r in rs),
                            mkt=m_share, tilt=(share - m_share) if m_share is not None else None, stocks=rs, flag=flag, fund=name in FUND_ROWS,
                            pl=sum(r["pl"] for r in rs if r["pl"] is not None) if cost else None))
    sectors.sort(key=lambda g: (g["fund"] or not g["x"], -g["share"]))

    mix = []
    for key, name, _tag, _tip in PHASES:
        sh = sum(g["share"] for g in sectors if g["run"] and g["run"]["phase"] == key)
        if sh:
            mix.append(dict(key=key, name=name, share=sh))
    rest = 100 - sum(x["share"] for x in mix)
    if rest > 0.05:
        mix.append(dict(key="none", name="Funds and unplaced", share=rest))
    share_of = lambda f: sum(g["share"] for g in sectors if f(g))  # noqa: E731
    cost = sum(r["cost"] for r in rows if r["cost"] is not None)
    return dict(rows=rows, sectors=sectors, mix=mix, total=total, n=len(rows), n_stock=len([r for r in rows if not r["fund"]]), px_date=px_date, skipped=skipped, src=src,
                ahead=share_of(lambda g: g["run"] and g["run"]["dir"] == "up"), behind=share_of(lambda g: g["run"] and g["run"]["phase"] == "falling"),
                turning=share_of(lambda g: g["run"] and g["run"]["phase"] == "turning"), funds=share_of(lambda g: g["fund"]),
                exits=[g for g in sectors if g["flag"] == "exit"], fading=[g for g in sectors if g["flag"] == "fading"],
                top=max([g for g in sectors if g["x"]] or sectors, key=lambda g: g["share"]),
                pl=sum(r["pl"] for r in rows if r["pl"] is not None), pl_pct=(sum(r["pl"] for r in rows if r["pl"] is not None) / cost * 100) if cost else None,
                outside=[r["symbol"] for r in rows if not r["in500"] and not r["fund"]])


PAGES = [("today", "Today", "Where money is going"), ("portfolio", "My portfolio", "What you hold against the sectors"),
         ("compare", "Compare", "Every number for every sector"), ("history", "History", "What the back-tests say")]


def alerts(board: list[dict], today: str, days: int = 7) -> list[dict]:
    """What is worth a look on the Today page: runs first seen in the last week, triggers that have fired, leaders that are fading."""
    from datetime import date as _d
    t0, out = _d.fromisoformat(today), []
    for x in board:
        run = x["run"]
        if not run:
            continue
        up = run["dir"] == "up"
        if run.get("seen") and (t0 - _d.fromisoformat(run["seen"])).days <= days:
            out.append(dict(key=x["r"]["key"], name=x["short"], kind="new", tone="pos" if up else "neg",
                            text=f"{'ahead of' if up else 'behind'} the market, first seen {_day(run['seen'], today)}"))
        if x["w"]["tone"] == "hit":
            out.append(dict(key=x["r"]["key"], name=x["short"], kind="hit", tone="hit", text=f"{'exit' if up else 'entry'} trigger fired: {x['w']['sub'][:1].lower()}{x['w']['sub'][1:]}" if x["w"]["sub"] else f"{'exit' if up else 'entry'} trigger fired"))
        if run.get("fading"):
            out.append(dict(key=x["r"]["key"], name=x["short"], kind="fade", tone="thin", text=f"{abs(run['off']):.1f}% off its peak against the market; at 8% the run counts as over"))
    order = {"new": 0, "hit": 1, "fade": 2}
    return sorted(out, key=lambda a: (order[a["kind"]], a["name"]))


def page(conn, grid: str = "industry", speed: str = "fut", view: str = "simple", cols: str = "price", user_id=None, page: str = "today", key: str = "", back: str = "today") -> dict:
    page = page if page in ("today", "portfolio", "compare", "history", "sector") else "today"
    back = back if back in ("today", "portfolio", "compare", "history") else "today"
    d = detail(conn, key) if page == "sector" and key else None
    if page == "sector" and not d:
        page = "today"
    view = "detailed" if page == "compare" else "simple"      # Today is the simple board, Compare the full one
    v = sector_calc.build(conn)
    if v.get("empty"):
        return dict(empty=True)
    grid = grid if grid in ("industry", "index", "theme") else "industry"
    speed, view, cols = ("cash" if speed == "cash" else "fut"), ("detailed" if view == "detailed" else "simple"), ("money" if cols == "money" else "price")
    bt = sector_bt.load(conn)
    G, today = bt.get("groups") or {}, v["last"]
    sets = dict(industry=v["industries"], index=[r for r in v["indices"] if r["name"] not in THEMES], theme=[r for r in v["indices"] if r["name"] in THEMES])
    rows = sorted(sets[grid], key=lambda r: (r["rank"].get("m6" if speed == "cash" else "m1") or 999))
    board = [_wrap(r, G, today) for r in rows]
    phases = []
    for key, name, tag, tip in PHASES:
        items = sorted([x for x in board if x["run"] and x["run"]["phase"] == key], key=lambda x: -abs(x["run"]["now"]))
        phases.append(dict(key=key, name=name, tag=tag, tip=tip, items=items[:PER_COL], more=max(0, len(items) - PER_COL), n=len(items)))
    table = sorted(board, key=lambda x: (ORDER.get((x["run"] or {}).get("phase"), 9), -((x["run"] or {}).get("now") or 0)))
    ups = sorted([x for x in board if x["run"] and x["run"]["dir"] == "up"], key=lambda x: -x["run"]["now"])
    dns = sorted([x for x in board if x["run"] and x["run"]["phase"] == "falling"], key=lambda x: x["run"]["now"])
    a50 = v["market"].get("a50")
    lead = ("Money is hiding in a few sectors." if a50 is not None and a50 < 40 else "Most sectors are rising together." if a50 is not None and a50 > 60 else "Money is split between sectors.")
    headline = dict(lead=lead, ups=[x["short"] for x in ups[:3]], dns=[x["short"] for x in dns[:3]], n_up=len(ups), n_dn=len([x for x in board if x["run"] and x["run"]["dir"] == "down"]),
                    n_turn=phases[3]["n"], n_fade=len([x for x in ups if x["run"].get("fading")]))
    q = lambda **kw: urlencode(dict(dict(mkt="in", page=page, grid=grid, speed=speed, cols=cols), **kw))  # noqa: E731
    pf_us, fx = None, None
    try:      # the US holdings ride along in the portfolio line (app/futures/us_sector.py); a problem there must not cost this page
        from app.db import get_market_conn
        from app.futures import us_sector
        up = us_sector.page(conn)
        pf_us = None if up.get("empty") else up.get("pf")
        if pf_us:
            with get_market_conn() as m:
                row = m.execute("SELECT rate FROM fx_rates WHERE pair = 'USDINR' ORDER BY fetched_at DESC LIMIT 1").fetchone()
            fx = row[0] if row else None
            pf_us = dict(pf_us, fx=fx, total_inr=pf_us["total"] * fx if fx else None, px_date=up.get("px_last"))
    except Exception:  # noqa: BLE001
        pf_us = None
    return dict(v, mkt="in", page=page, pages=PAGES, back=back, d=d, alerts=alerts(board, today), grid=grid, speed=speed, view=view, pf_us=pf_us, cols=cols, board=board, table=table, phases=phases, headline=headline, bt=bt, cards=bt.get("cards") or {},
                counts={k: len(x) for k, x in sets.items()}, card_in=_card_rows(bt.get("cards") or {}, "in"), card_out=_card_rows(bt.get("cards") or {}, "out"), status=sector_views.status(conn, v), rot_d=sector_views.rotation_svg(rows, "rot_d"),
                rot_w=sector_views.rotation_svg(rows, "rot_w"), tests=sector_views.tests(), q=q, today=today, pf=portfolio(conn, user_id, v, G, today),
                playbook=sorted(board, key=lambda x: (0 if (x["b"].get("entry") and x["b"].get("exit")) else 1 if (x["b"].get("entry") or x["b"].get("exit")) else 2 if x["b"].get("why") != "short" else 3,
                                                      x["r"]["name"])))


def valuation(conn, name: str | None, run: dict | None) -> dict | None:
    """The sector index's P/E and earnings against its own 1, 3 and 5 years, and the current run split into earnings and P/E (price = earnings x P/E).
    Earnings are the index's trailing earnings as NSE's P/E implies them (close / P/E). None where the index has under a year of P/E history."""
    if not name:
        return None
    rows = [r for r in conn.execute("SELECT date, close, pe FROM index_hist WHERE name = ? AND close IS NOT NULL AND pe IS NOT NULL AND pe > 0 AND pe < 150 ORDER BY date", (name,))]
    if len(rows) < 250:
        return None
    dates, close, pe = [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]
    eps = [c / p for c, p in zip(close, pe)]
    out = []
    for y, k in ((1, 250), (3, 750), (5, 1250)):
        if len(pe) < k:
            out.append(dict(y=y, short=True))
            continue
        w = sorted(pe[-k:])
        out.append(dict(y=y, lo=w[0], med=w[len(w) // 2], hi=w[-1], pct=round(100 * sum(1 for x in w if x <= pe[-1]) / len(w)),
                        eps_g=((eps[-1] / eps[-k]) ** (1 / y) - 1) * 100, price_g=((close[-1] / close[-k]) ** (1 / y) - 1) * 100))
    split = None
    if run and run.get("dir") == "up":
        i = next((j for j, d in enumerate(dates) if d >= run["since"]), None)
        if i is not None and i < len(dates) - 5:
            pc, ec, rc = (close[-1] / close[i] - 1) * 100, (eps[-1] / eps[i] - 1) * 100, (pe[-1] / pe[i] - 1) * 100
            split = dict(since=dates[i], price=pc, eps=ec, pe=rc, pe_from=pe[i], pe_to=pe[-1], led="earnings" if ec >= rc else "rerating")
    return dict(index=name, pe=pe[-1], date=dates[-1], first=dates[0], rows=out, split=split)


def detail(conn, key: str) -> dict | None:
    d = sector_views.detail(conn, key)
    if not d:
        return None
    bt = sector_bt.load(conn)
    b = dict((bt.get("groups") or {}).get(key) or {})
    r, today = d["r"], d["last"]
    b.setdefault("name", r["name"])
    tn = tones(r)
    held = [t for t in b.get("tested") or [] if t.get("held")]
    vname = b.get("source") if b.get("borrowed") else (r["name"] if r.get("kind") == "index" else None)
    return dict(d, val2=valuation(conn, vname, b.get("run")), b=b, run=b.get("run"), typ=b.get("typ") or {}, tones=tn, verdict=verdict(r, b, tn), svg=run_svg(b, today), line=run_line(b, today), w=watch(b), today=today,
                tested_in=[t for t in b.get("tested") or [] if t["side"] == "in"], tested_out=[t for t in b.get("tested") or [] if t["side"] == "out"], held=held,
                bt=dict(th=bt.get("th"), bar=bt.get("bar"), computed=bt.get("computed"), asof=bt.get("asof")), day=lambda iso: _day(iso, today))
