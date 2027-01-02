"""The view models the futures tracker's pages are built from: the list (with its overview cards), and a stock's page (Data tab and Plan and agents tab).
Plain dicts, ready for the templates; nothing here writes, and nothing here changes a figure that derive.py produced."""
import json
from datetime import date, datetime, timedelta, timezone

from app.futures import buckets as bucketmod, charts, derive, history, plan as planmod, store, streak
from app.futures.derive import d_label, d_short, fnum, mean, pct, sg

IST = timezone(timedelta(hours=5, minutes=30))
BUCKETS = (("open", "Open", "positions you hold"),
           ("buy", "Buy plans", "analysed by the four agents and rated Buy or Overweight, with a plan to enter"),
           ("potential", "Potential", "analysed, but not a buy yet: Hold, or a gate blocks it; staged entries may still apply"),
           ("watching", "Watching", "very high delivery on up days in the last 10 sessions, not analysed yet"))
NEAR_TRIGGER_NOTE = "Day type: LB long buildup, SC short covering, SB short buildup, LU long unwinding."


# ------------------------------------------------------------------------------------------------------------------------ strips for the list
_CHART_VAR = {"pos": "c-up", "neg": "c-down", "structure": "c-st"}      # the chart colours chosen to stay apart under colour-vision deficiencies (futures.css)


def _mix(var: str, alpha: float) -> str:
    return f"color-mix(in srgb, var(--{_CHART_VAR.get(var, var)}) {round(max(0.08, min(alpha, 1.0)) * 100)}%, transparent)"


def _hatch(var: str, angle: int) -> str:
    """Closing positions (short covering, long unwinding) are striped rather than pale, so the two stay apart without relying on colour."""
    c = f"var(--{_CHART_VAR[var]})"
    return f"repeating-linear-gradient({angle}deg, {c} 0 2px, color-mix(in srgb, {c} 14%, transparent) 2px 4px)"


def strips(D: dict) -> dict:
    """Five 10-session strips: [(css background, tooltip)]. Intensity grows with the size of the move or the ratio to normal."""
    w0 = D["win0"]
    idx = range(w0, D["n"])
    b = D["base"]
    out = dict(price=[], vol=[], deliv=[], fut=[], fvol=[])
    for i in idx:
        day = d_short(D["dates"][i])
        chg = D["chg"][i]
        out["price"].append((_mix("pos" if (chg or 0) >= 0 else "neg", 0.22 + 0.7 * min(abs(chg or 0), 3) / 3), f"{day}: {sg(chg, 2)}%"))
        r = (D["vol"][i] / b["vol"]) if b["vol"] and D["vol"][i] is not None else None
        out["vol"].append((_mix("structure", 0.12 + (r - 0.4) / 1.6 * 0.85) if r is not None else "transparent", f"{day}: volume {fnum(r, 2)}× normal"))
        r = (D["dq"][i] / b["dq"]) if b["dq"] and D["dq"][i] is not None else None
        up = (D["c"][i] or 0) >= (D["pc"][i] or 0)
        out["deliv"].append((_mix("pos" if up else "neg", 0.12 + (r - 0.4) / 1.6 * 0.85) if r is not None else "transparent", f"{day}: delivered {fnum(r, 2)}× normal ({'up' if up else 'down'} day)"))
        cl = D["cls"][i]
        bg = {"LB": _mix("pos", 0.95), "SC": _hatch("pos", 45), "SB": _mix("neg", 0.95), "LU": _hatch("neg", -45)}.get(cl, "transparent")
        out["fut"].append((bg, f"{day}: {derive.CLS_NAME.get(cl, 'no futures day type')}"))
        r = (D["fvol"][i] / b["fvol"]) if b["fvol"] and D["fvol"][i] is not None else None
        out["fvol"].append((_mix("structure", 0.12 + (r - 0.4) / 1.6 * 0.85) if r is not None else "transparent", f"{day}: futures volume {fnum(r, 2)}× normal"))
    return out


# ------------------------------------------------------------------------------------------------------------------------ overview cards
def _next_session(conn, last: str) -> str:
    hols = {r["date"] for r in conn.execute("SELECT date FROM calendar WHERE kind = 'Holiday'")}
    d = date.fromisoformat(last)
    while True:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in hols:
            return d.isoformat()


def status_line(conn) -> dict:
    last = derive.last_session(conn)
    out = dict(last=last, last_label=d_label(last) if last else None, warnings=[], pulled_at=store.get_meta(conn, "last_pull_at"))
    try:
        out["warnings"] = json.loads(store.get_meta(conn, "last_pull_warnings", "[]") or "[]")
    except ValueError:
        pass
    if last:
        nxt = _next_session(conn, last)
        out["next_label"] = d_label(nxt)
        now = datetime.now(IST)
        out["due_now"] = now.date().isoformat() >= nxt and now.hour >= 19
        out["sessions"] = conn.execute("SELECT COUNT(*) FROM session").fetchone()[0]
    return out


def overview(conn, tracked_symbols: list[str], plans: dict) -> dict:
    """The cards above the list: Nifty against its 200-day average, FII cash flows, FII stock futures, what is coming up, and the budget."""
    sess = derive.sessions(conn)
    last = sess[-1]
    cards: dict = {}
    nd = derive.nifty_daily(conn, last)
    row = conn.execute("SELECT close, change_pct FROM index_day WHERE name = ? AND date = ?", (derive.MARKET_INDEX, last)).fetchone()
    if nd and row:
        dma = sum(c for _, c in nd[-200:]) / min(200, len(nd)) if len(nd) >= 200 else None
        cards["nifty"] = dict(close=row["close"], chg=row["change_pct"], dma200=dma, rel=pct(row["close"], dma) if dma else None)
    # a running total from derive.TRACK_FROM that grows with each pull, not a window that rolls; the last ten sessions stay beside it
    flows = [r for r in conn.execute("SELECT date, fii_cash, dii_cash FROM market_day WHERE date >= ? AND date <= ? AND fii_cash IS NOT NULL ORDER BY date", (derive.TRACK_FROM, last))]
    if flows:
        t10 = flows[-10:]
        cards["flows"] = dict(n=len(flows), fii=sum(r["fii_cash"] for r in flows), dii=sum(r["dii_cash"] for r in flows), first=flows[0]["date"], last=flows[-1]["date"],
                              buy_days=sum(1 for r in flows if r["fii_cash"] > 0), n10=len(t10), fii10=sum(r["fii_cash"] for r in t10), dii10=sum(r["dii_cash"] for r in t10),
                              recent=[(r["date"], r["fii_cash"]) for r in flows[-3:]])
    m = conn.execute("SELECT * FROM market_day WHERE date = ?", (last,)).fetchone()
    if m and m["fii_stk_long"] is not None:
        cards["positions"] = dict(stk=m["fii_stk_long"] - m["fii_stk_short"], idx=m["fii_idx_long"] - m["fii_idx_short"],
                                  ls=(m["fii_idx_long"] / m["fii_idx_short"]) if m["fii_idx_short"] else None)
    ctx = history.market_context(conn, last)      # where these sit against the last year (mkt_hist); missing where the history is short
    if "flows" in cards:
        cards["flows"].update(ctx=history.ctx_text(ctx.get("fii10")), dii_ctx=history.ctx_text(ctx.get("dii10")))
    if "positions" in cards:
        cards["positions"].update(ctx=history.ctx_text(ctx.get("fii_stk"), "the last 52 weeks"), ls_ctx=history.ctx_text(ctx.get("fii_ls"), "the last 52 weeks"))
    if "vix" in ctx:
        cards["vix"] = dict(value=ctx["vix"]["value"], ctx=history.ctx_text(ctx["vix"]))
    try:      # India VIX, US yields and crude oil: the outside numbers that move foreign money (world.py)
        from app.futures import world
        world.refresh_in_background(conn)
        cards["world"] = world.cards(conn, last)
        if "vix" in cards["world"] and "vix" in cards:
            cards["world"]["vix"]["ctx"] = cards["vix"]["ctx"]
    except Exception:  # noqa: BLE001 - a database from before world_day existed, opened read-only
        cards["world"] = {}
    # coming up: exchange holidays and the next monthly expiry in the next three weeks, plus the results dates of tracked stocks
    horizon = (date.fromisoformat(last) + timedelta(days=24)).isoformat()
    ups = []
    for r in conn.execute("SELECT date, event FROM calendar WHERE date > ? AND date <= ? ORDER BY date", (last, horizon)):
        ups.append((r["date"], r["event"]))
    exp = conn.execute("SELECT MIN(expiry) FROM fut_day WHERE date = ? AND expiry > ?", (last, last)).fetchone()[0]
    if exp and exp <= horizon:
        ups.append((exp, f"{date.fromisoformat(exp):%b} F&O expiry"))
    if tracked_symbols:
        q = f"SELECT symbol, date FROM event WHERE kind = 'meeting' AND date > ? AND date <= ? AND title LIKE '%Result%' AND symbol IN ({','.join('?' * len(tracked_symbols))}) ORDER BY date"
        seen = set()
        for r in conn.execute(q, [last, horizon, *tracked_symbols]):
            if (r["symbol"], r["date"]) not in seen:
                seen.add((r["symbol"], r["date"]))
                ups.append((r["date"], f"{r['symbol']} results"))
    cards["upcoming"] = [(d_label(d), e) for d, e in sorted(set(ups))[:6]]
    st = planmod.settings(conn)
    risks = []
    for p in plans.values():
        if p["levels"]:
            lot = derive.lot_ref(conn, p["symbol"], last)
            r = planmod.risk_per_lot(p["levels"], lot)
            if r:
                risks.append((r["min"], r["max"]))
    cards["budget"] = dict(budget=st["budget"], max_loss=st["max_loss"], budget_set=st["budget_set"],
                           risk_lo=min((a for a, _ in risks), default=None), risk_hi=max((b for _, b in risks), default=None), n_plans=len(risks))
    return cards


DAILY = {"nifty": "Nifty 50 against its 200-day average", "vix": "India VIX", "yields": "US bond yields", "crude": "Crude oil",
         "flows": "FII and DII cash buying", "positions": "FII futures positions"}


def overview_daily(conn, key: str, n: int = 30) -> dict | None:
    """The day-by-day record behind one of the cards above the list, newest first. Each cell is (text, tone); tone is 'pos', 'neg' or ''."""
    if key not in DAILY:
        return None
    n = n if n in (30, 90, 250, 1000) else 30
    sess = derive.sessions(conn)
    last = sess[-1] if sess else "9999"
    tone = lambda x, flip=False: "" if x is None or x == 0 else ("pos" if (x > 0) != flip else "neg")  # noqa: E731
    num = lambda x, nd=2: "—" if x is None else f"{x:,.{nd}f}"  # noqa: E731
    sgn = lambda x, nd=2, unit="": "—" if x is None else f"{x:+,.{nd}f}{unit}"  # noqa: E731
    rows, cols, note = [], [], ""
    if key == "nifty":
        nd = derive.nifty_daily(conn, last)
        cols, note = ["Date", "Close", "Day", "200-day average", "Above or below it"], "NSE closes for the sessions the tracker holds, Yahoo before that. Half size applies while the weekly close is below the 200-day average."
        closes = [c for _, c in nd]
        for i in range(len(nd) - 1, max(len(nd) - 1 - n, 0), -1):
            d, c = nd[i]
            chg = pct(c, closes[i - 1]) if i else None
            dma = sum(closes[i - 199:i + 1]) / 200 if i >= 199 else None
            rel = pct(c, dma) if dma else None
            rows.append([(d_label(d), ""), (num(c), ""), (sgn(chg, 2, "%"), tone(chg)), (num(dma, 0), ""), (sgn(rel, 1, "%"), tone(rel))])
    elif key == "vix":
        cols, note = ["Date", "India VIX", "Day", "10 sessions", "Nifty on the day"], "A rising VIX is shown in red: bigger expected swings, so stops are hit more easily."
        h = [dict(r) for r in conn.execute("SELECT date, vix, nifty FROM mkt_hist WHERE date <= ? AND vix IS NOT NULL ORDER BY date", (last,))]
        for i in range(len(h) - 1, max(len(h) - 1 - n, 0), -1):
            r, p1, p10 = h[i], h[i - 1] if i else None, h[i - 10] if i >= 10 else None
            c1, c10 = (r["vix"] - p1["vix"]) if p1 else None, (r["vix"] - p10["vix"]) if p10 else None
            nc = pct(r["nifty"], p1["nifty"]) if p1 and r["nifty"] and p1["nifty"] else None
            rows.append([(d_label(r["date"]), ""), (num(r["vix"]), ""), (sgn(c1), tone(c1, True)), (sgn(c10), tone(c10, True)), (sgn(nc, 2, "%"), tone(nc))])
    elif key in ("yields", "crude"):
        a, b = ("us10y", "us5y") if key == "yields" else ("brent", "wti")
        S = {k: {r["date"]: r["close"] for r in conn.execute("SELECT date, close FROM world_day WHERE name = ? ORDER BY date", (k,))} for k in (a, b)}
        dates = sorted(set(S[a]) | set(S[b]))
        if key == "yields":
            cols, note = ["Date", "10-year", "Day", "10 sessions", "5-year", "Day"], "US Treasury yields in percent, Yahoo Finance daily closes; changes in basis points (100 bp is 1 percentage point). Rising yields are shown in red: they pull foreign money out of markets like India."
        else:
            cols, note = ["Date", "Brent", "Day", "10 sessions", "WTI", "Day"], "Dollars a barrel, Yahoo Finance daily closes. Dearer crude is shown in red: it raises India's import bill and weakens the rupee."
        def chg(k, i, back):
            v, w = S[k].get(dates[i]), S[k].get(dates[i - back]) if i >= back else None
            if v is None or w is None:
                return None
            return (v - w) * 100 if key == "yields" else (v / w - 1) * 100 if w else None
        u, ndp = (" bp", 0) if key == "yields" else ("%", 1)
        pre, suf = ("", "%") if key == "yields" else ("$", "")
        val = lambda v: "—" if v is None else f"{pre}{v:,.2f}{suf}"  # noqa: E731
        for i in range(len(dates) - 1, max(len(dates) - 1 - n, 0), -1):
            a1, a10, b1 = chg(a, i, 1), chg(a, i, 10), chg(b, i, 1)
            rows.append([(d_label(dates[i]), ""), (val(S[a].get(dates[i])), ""), (sgn(a1, ndp, u), tone(a1, True)), (sgn(a10, ndp, u), tone(a10, True)), (val(S[b].get(dates[i])), ""), (sgn(b1, ndp, u), tone(b1, True))])
    elif key == "flows":
        cols = ["Date", "FII cash", "DII cash", "Both", "FII, last 10 sessions", f"FII since {d_short(derive.TRACK_FROM)}", "Nifty on the day"]
        note = "Rupees crore, bought minus sold in the cash market (TapeTide's compilation of exchange data). The running total starts where the card's does."
        h = [dict(r) for r in conn.execute("SELECT date, fii_cash, dii_cash, nifty FROM mkt_hist WHERE date <= ? AND fii_cash IS NOT NULL ORDER BY date", (last,))]
        run, tot = 0.0, {}
        for r in h:
            if r["date"] >= derive.TRACK_FROM:
                run += r["fii_cash"]
                tot[r["date"]] = run
        for i in range(len(h) - 1, max(len(h) - 1 - n, 0), -1):
            r, p1 = h[i], h[i - 1] if i else None
            f10 = sum(x["fii_cash"] for x in h[max(0, i - 9):i + 1]) if i >= 9 else None
            both = r["fii_cash"] + (r["dii_cash"] or 0)
            nc = pct(r["nifty"], p1["nifty"]) if p1 and r["nifty"] and p1["nifty"] else None
            rows.append([(d_label(r["date"]), ""), (sgn(r["fii_cash"], 0), tone(r["fii_cash"])), (sgn(r["dii_cash"], 0), tone(r["dii_cash"])), (sgn(both, 0), tone(both)), (sgn(f10, 0), tone(f10)),
                         (sgn(tot.get(r["date"]), 0), tone(tot.get(r["date"]))), (sgn(nc, 2, "%"), tone(nc))])
    else:
        cols = ["Date", "FII stock futures, net", "Day", "FII index futures, net", "Index long / short", "Stocks adding longs / covering", "Adding shorts / unwinding", "Nifty on the day"]
        note = "NSE participant-wise open interest, in contracts (lakh = 100,000). The last two columns count F&O stocks by their day type; they exist only for the sessions the tracker has stored."
        md = {r["date"]: dict(r) for r in conn.execute("SELECT date, fii_idx_long, fii_idx_short, fii_stk_long, fii_stk_short, lb, sc, sb, lu FROM market_day")}
        h = [dict(r) for r in conn.execute("SELECT date, fii_stk_net, fii_idx_ls, nifty FROM mkt_hist WHERE date <= ? AND fii_stk_net IS NOT NULL ORDER BY date", (last,))]
        for i in range(len(h) - 1, max(len(h) - 1 - n, 0), -1):
            r, p1, m = h[i], h[i - 1] if i else None, md.get(h[i]["date"]) or {}
            dchg = (r["fii_stk_net"] - p1["fii_stk_net"]) if p1 else None
            idx = (m["fii_idx_long"] - m["fii_idx_short"]) if m.get("fii_idx_long") is not None and m.get("fii_idx_short") is not None else None
            nc = pct(r["nifty"], p1["nifty"]) if p1 and r["nifty"] and p1["nifty"] else None
            lakh = lambda x: "—" if x is None else f"{x / 100000:+,.2f} lakh"  # noqa: E731
            rows.append([(d_label(r["date"]), ""), (lakh(r["fii_stk_net"]), tone(r["fii_stk_net"])), (lakh(dchg), tone(dchg)), (lakh(idx), tone(idx)), (num(r["fii_idx_ls"]), ""),
                         (f"{m['lb']} / {m['sc']}" if m.get("lb") is not None else "—", ""), (f"{m['sb']} / {m['lu']}" if m.get("sb") is not None else "—", ""), (sgn(nc, 2, "%"), tone(nc))])
    return dict(key=key, title=DAILY[key], note=note, cols=cols, rows=rows, n=n, sizes=[(30, "30 sessions"), (90, "90"), (250, "1 year"), (1000, "All")])


def latest_runs(conn) -> dict[str, dict]:
    return {r["symbol"]: dict(r) for r in conn.execute(
        "SELECT a.* FROM agent_run a JOIN (SELECT symbol, MAX(started_at) AS m FROM agent_run GROUP BY symbol) b ON a.symbol = b.symbol AND a.started_at = b.m")}


# ------------------------------------------------------------------------------------------------------------------------ the list

PLAN_WATCH_PRICES = "/Users/jaydeepsarraf/fno-agents/data/plan_watch_prices.json"   # written by the 15-minute price watch (fno-agents/scripts/plan_watch.py)


def watch_snapshot() -> dict | None:
    """The price watch's last check: {at (IST), age_min, today, prices {symbol: {ltp, bar}}}, or None when it has never run."""
    try:
        d = json.loads(open(PLAN_WATCH_PRICES).read())
        at = datetime.fromisoformat(d["at"]).astimezone(IST)
    except (OSError, ValueError, KeyError):
        return None
    now = datetime.now(IST)
    return dict(at=at, label=at.strftime("%H:%M"), age_min=int((now - at).total_seconds() // 60), today=at.date() == now.date(), prices=d.get("prices") or {})


def positions(conn, symbols: list[str], plans: dict, last: str) -> list[dict]:
    """Status cards for the stocks the user holds, from real stored data: the fills (date, price, lots), the held contract's own closing price and open interest
    from NSE's F&O file (so the open result is marked to the futures contract, not to the cash price), the plan's stop and next target, and the price watch's
    live cash price when it ran today (shown beside it, with an estimated futures figure from the last basis, labelled as an estimate)."""
    snap = watch_snapshot()
    months = {m: i + 1 for i, m in enumerate(derive.MON)}
    out = []
    for s in symbols:
        fills = [dict(r) for r in conn.execute("SELECT * FROM fill WHERE symbol = ? ORDER BY date DESC, id DESC", (s,))]
        buys = sorted((f for f in fills if f["kind"] == "buy"), key=lambda f: (f["date"], f["id"]))
        if not buys:
            continue
        mon = months.get((buys[0].get("contract") or "")[:3].title())
        q = "SELECT * FROM fut_day WHERE symbol = ? AND expiry >= ?" + (" AND CAST(strftime('%m', expiry) AS INTEGER) = ?" if mon else "") + " ORDER BY expiry, date DESC"
        args = [s, last] + ([mon] if mon else [])
        rows = [dict(r) for r in conn.execute(q, args)]
        if not rows:
            continue
        exp = rows[0]["expiry"]
        rows = [r for r in rows if r["expiry"] == exp]                       # newest first, one contract
        cur = rows[0]
        lot = cur["lot"] or 1
        px = cur["settle"] or cur["close"]
        pos = position(fills, lot, px)
        if not pos:
            continue
        entry_date = buys[0]["date"]
        at_entry = next((r for r in rows if r["date"] <= entry_date), None)
        prev = rows[1] if len(rows) > 1 else None
        cash = conn.execute("SELECT close FROM cash_day WHERE symbol = ? AND date = ?", (s, cur["date"])).fetchone()
        basis = (px - cash["close"]) if cash and cash["close"] else None
        live = snap["prices"].get(s) if snap and snap["today"] else None
        est = (live["ltp"] + basis) if live and basis is not None else None
        agg = conn.execute("SELECT cls, oi_all, d_oi FROM fut_agg WHERE symbol = ? AND date = ?", (s, cur["date"])).fetchone()
        p = plans.get(s) or planmod.get_plan(conn, s)
        stops = [x["price"] for x in p["levels"] if x["kind"] == "stop"]
        stop = min(stops) if stops else None
        mark = est if est is not None else px
        tgts = sorted(x["price"] for x in p["levels"] if x["kind"] == "target" and x["price"] > mark)
        oi_lots = (cur["oi"] or 0) / lot
        out.append(dict(
            symbol=s, lots=pos["lots"], avg=pos["avg"], lot=lot, contract=f"{derive.MON[date.fromisoformat(exp).month - 1]} future", expiry=exp, expiry_label=d_label(exp),
            days_left=(date.fromisoformat(exp) - date.fromisoformat(last)).days, entry_date=entry_date, entry_label=d_label(entry_date),
            held_days=sum(1 for d in derive.sessions(conn) if d > entry_date), fills_n=len(buys),
            price=px, price_date=d_label(cur["date"]), pnl=pos["pnl"], pnl_pct=pos["pct"], day_chg=(pct(px, prev["close"]) if prev and prev["close"] else None),
            live=live["ltp"] if live else None, live_label=(f"{snap['label']} IST" if live else None), est=est, est_pnl=((est - pos["avg"]) * pos["lots"] * lot) if est is not None else None,
            oi_lots=oi_lots, oi_chg_day=((cur["d_oi"] or 0) / lot) if cur["d_oi"] is not None else None,
            oi_since=(pct(cur["oi"], at_entry["oi"]) if at_entry and at_entry["oi"] else None), oi_at_entry=((at_entry["oi"] or 0) / lot) if at_entry else None,
            day_type=derive.CLS_NAME.get(agg["cls"]) if agg else None, vol=cur["volume"],
            stop=stop, stop_pct=pct(mark, stop) if stop else None, stop_loss=(max(pos["avg"] - stop, 0) * pos["lots"] * lot) if stop else None,
            target=tgts[0] if tgts else None, target_pct=pct(tgts[0], mark) if tgts else None, plan_status=planmod.STATUSES.get(p["status"] or "none", planmod.STATUSES["none"]),
            headline=p.get("headline"), exits=p.get("exits")))
    return out


def sector_map(conn) -> dict[str, dict]:
    """Each stock's industry, that industry's phase against the market and where the stock's flow score sits beside it (the Sector rotation tab's own reading).
    Empty when the sector tables have not been built: the list then shows the plain sector name."""
    try:
        from app.futures import sector_bt, sector_calc
        v = sector_calc.build(conn)
        if v.get("empty"):
            return {}
        G = sector_bt.load(conn).get("groups") or {}
    except Exception:  # noqa: BLE001  the list must open even if the sector engine cannot
        return {}
    out: dict[str, dict] = {}
    for r in v["industries"]:
        run = (G.get(r["key"]) or {}).get("run") or {}
        sc, fut = r.get("score") or {}, r.get("fut") or {}
        base = dict(key=r["key"], name=r["name"], rank=r["rank"].get("m1"), of=r.get("of"), rs=r["rs"].get("m1"), phase=run.get("phase"), fading=run.get("fading"), now=run.get("now"),
                    days=run.get("days"), score_in=sc.get("in_"), score_out=sc.get("out"), fut_net=fut.get("net_pct"), group=None)
        for m in r["members"]:
            out.setdefault(m["symbol"], dict(base))
    labels = dict(with_=("with", "With the sector", "Money in the stock and in its sector"), alone=("alone", "Standing alone", "Money in the stock, its sector is not helping: usually company news"),
                  weak=("weak", "Weak in a weak sector", "Money leaving both the stock and its sector"))
    for k, lab in labels.items():
        for h in v["feed"][k]:
            if h["symbol"] in out:
                out[h["symbol"]]["group"] = lab
    return out


PHASE_ORDER = {"leading": 0, "starting": 1, "turning": 2, "falling": 3}


def list_page(conn, scope: str = "all", q: str = "", sort: str = "score5") -> dict:
    scope = "all"                                    # one list of every F&O stock; the plan, position and watch groups show as the badge in each row
    sess = derive.sessions(conn)
    if not sess:
        return dict(empty=True, status=status_line(conn), scope=scope, q=q, sort=sort, counts={}, groups=[])
    last = sess[-1]
    tracked = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM tracked ORDER BY added_at")}   # only names, sector indexes and notes now
    runs = latest_runs(conn)
    fno = derive.fno_symbols(conn)
    bucket_of = bucketmod.classify(conn, fno)       # open / planned / watching, worked out from the fills, the analyses and the delivery rule
    plans = {s: planmod.get_plan(conn, s) for s in bucket_of}
    counts = dict(all=len(fno), **{k: sum(1 for b in bucket_of.values() if b == k) for k, _, _ in BUCKETS})
    pool = list(fno)
    sectors = sector_map(conn)
    needle = (q or "").strip().upper()
    names = derive.market_names(pool)
    held = streak.streaks(conn, last)                 # how many sessions running each stock has scored +4 or more (and +5)
    pool = [s for s in pool if not needle or needle in s or needle in (names.get(s, {}).get("name") or "").upper() or needle in (tracked.get(s, {}).get("name") or "").upper()]
    rows = []
    for s in pool:
        D = derive.stock_series(conn, s, light=True)
        if not D:
            continue
        S = derive.summary(D, conn, s)
        t = tracked.get(s)
        bucket = bucket_of.get(s)
        p = plans.get(s) or planmod.get_plan(conn, s)
        nm = names.get(s, {})
        G = derive.gates(conn, s)
        lot = D["lot"]
        near = conn.execute("SELECT close, underlying FROM fut_day WHERE symbol = ? AND date = ? AND expiry >= ? ORDER BY expiry LIMIT 1", (s, last, last)).fetchone()
        risk = planmod.risk_per_lot(p["levels"], lot) if p["levels"] else None
        trig = planmod.evaluate(p["triggers"], D, S, G) if p["triggers"] else []
        run = runs.get(s)
        trend = derive.trend(conn, s) if bucket else {}
        status = planmod.STATUSES.get(p["status"] or "none", planmod.STATUSES["none"])
        bd = history.buying(conn, s)                     # the smart-money scan's reading of the last three sessions; only when it ends on the list's last session
        if bd and bd["date"] != last:
            bd = None
        bs = history.buy_stop(conn, s, last)             # the scan's stop for a buy at the last close and what one lot loses to it
        if bs and bs["expiry"]:
            bs["month"] = derive.MON[date.fromisoformat(bs["expiry"]).month - 1]
        rows.append(dict(buy=bd, stop=bs, sec=sectors.get(s),

            symbol=s, name=(t or {}).get("name") or derive.pretty_name(nm.get("name"), s), sector=nm.get("sector"), lot=lot, bucket=bucket, tracked=bool(bucket),
            close=D["c"][-1], chg=D["chg"][-1], ret=S.get("chg2w"), rel=S.get("rel_nifty"), strips=strips(D), score=S.get("score"), parts=list(S["parts"].values()) if S.get("parts") else [],
            money=S.get("money"), enough=S.get("enough"), score_old=S.get("score_legacy"), year_x=(S.get("own") or {}).get("x250"), year_pct=(S.get("own") or {}).get("pct"),
            stage=trend.get("stage"), stage_slope=trend.get("wma30_slope"), stage_mrs=trend.get("mrs"), oi_chg=S.get("oi_chg_pct"), basis=derive.pct(near["close"], near["underlying"]) if near else None,
            mwpl=G.get("mwpl"), banned=G.get("banned"), results=G.get("next_results"), fno_since=S.get("fno_since"), leaving=G.get("last_expiry") if G.get("leaving") else None,
            plan_status=status, headline=p.get("headline"), risk=risk, triggers_met=sum(1 for x in trig if x["state"] == "met"), triggers_n=len(trig),
            run=run, last_label=d_label(D["last"]),
            score5=derive.score_short(D), score3=derive.score_short(D, n=3),
            fresh=held.get(s), fresh_label=streak.label(held.get(s), S.get("score")),
            fresh_since=d_short((held.get(s) or {}).get("since5") or (held.get(s) or {}).get("since4")) if held.get(s) else None))
    key = {"score": lambda r: (-(r["score"] if r["score"] is not None else -99), -(r["rel"] or 0)), "return": lambda r: -(r["ret"] if r["ret"] is not None else -999),
           # sectors ahead of the market first, then by the sector's 1-month rank, best score first inside each sector
           "sector": lambda r: (PHASE_ORDER.get((r["sec"] or {}).get("phase"), 9), (r["sec"] or {}).get("rank") or 999, (r["sec"] or {}).get("name") or r["sector"] or "~",
                                -(r["score5"] if r.get("score5") is not None else -99)),
           "name": lambda r: r["symbol"], "results": lambda r: (r["results"] or "9999",),
           "score5": lambda r: (-(r["score5"] if r.get("score5") is not None else -99), -(r["score"] if r["score"] is not None else -99), -(r["rel"] or 0)),
           "score3": lambda r: (-(r["score3"] if r.get("score3") is not None else -99), -(r["score5"] if r.get("score5") is not None else -99), -(r["rel"] or 0)),
           # newly strong first: stocks at +4 or more by how recently they got there (day 1 first), +5 ahead of +4 on the same day; the rest after, by score
           "fresh": lambda r: ((0, (r["fresh"]["day5"] if (r["score"] or 0) >= streak.TOP and r["fresh"]["day5"] else r["fresh"]["day4"]), -(r["score"] or 0), -(r["rel"] or 0))
                               if r.get("fresh_label") else (1, 0, -(r["score"] if r["score"] is not None else -99), -(r["rel"] or 0))),
           # heavy up days first (the last session, then one and two sessions back), biggest delivered rupees first; everything else after, by delivered rupees
           "buying": lambda r: (((r["buy"] or {}).get("ago") if (r["buy"] or {}).get("ago") is not None else 9), -((r["buy"] or {}).get("dlv_cr") or 0))
           }.get(sort, None) or (lambda r: (-(r["score5"] if r.get("score5") is not None else -99), -(r["score"] if r["score"] is not None else -99), -(r["rel"] or 0)))
    rows.sort(key=key)
    how = ("buying with volume (heavy up days in the last 3 sessions first)" if sort == "buying" else "sector phase, then the sector's 1-month rank" if sort == "sector"
           else "newest at +4 or more first (day 1, then day 2, ...)" if sort == "fresh" else "5-session score" if sort == "score5" else "3-session score" if sort == "score3" else "10-session score" if sort == "score" else sort)
    groups = [dict(key="all", title="Tracked: every F&O stock", note=f"{len(rows)} shown · sorted by {how}", rows=rows)]
    return dict(empty=False, status=status_line(conn), scope=scope, q=q, sort=sort, counts=counts, groups=groups,
                held=[], watch=watch_snapshot(),       # the open-positions card is off the list page; positions() is kept, unused, in case it returns
                overview=overview(conn, list(bucket_of), plans), index_names=derive.index_names(conn))


# ------------------------------------------------------------------------------------------------------------------------ the stock page
def _story(D: dict, S: dict) -> list[dict]:
    """A few plain sentences about the window, written from the numbers: [{'head', 'text'}]."""
    out = []
    if not S.get("enough"):
        return [dict(head="Not enough history yet.", text=f"{S.get('window', 0)} sessions in the window and {S.get('baseline', 0)} in the baseline are stored; the checks need 10 and 10.")]
    win = range(D["win0"], D["n"])
    base_dq = D["base"]["dq"]
    # heaviest delivery day
    if base_dq:
        i = max(win, key=lambda j: D["dq"][j] or 0)
        r = D["dq"][i] / base_dq
        tail = f", with fresh longs ({derive.sg(D['doi'][i], 0)} lots)" if D["cls"][i] == "LB" else f", with fresh shorts ({derive.sg(D['doi'][i], 0)} lots)" if D["cls"][i] == "SB" else (f" while open interest fell ({D['cls'][i]})" if D["cls"][i] else "")
        out.append(dict(head=f"Heaviest delivery: {d_label(D['dates'][i])}.", text=f"{D['dq'][i] / 1e5:.1f} lakh shares delivered ({D['dp'][i]:.1f}%, {r:.1f}× normal) on a {derive.sg(D['chg'][i], 1)}% day{tail}."))
        two = [j for j in win if (D["dq"][j] or 0) >= derive.HEAVY * base_dq and D["cls"][j] == "SB"]
        if two:
            j = two[0]
            out.append(dict(head=f"A two-way day: {d_label(D['dates'][j])}.", text=f"Delivery was {D['dp'][j]:.1f}% ({D['dq'][j] / base_dq:.1f}× normal) but fresh shorts came in ({derive.sg(D['doi'][j], 0)} lots). Heavy delivery with fresh shorts is not clean buying."))
    # the last two sessions
    last2 = [D["cls"][-2], D["cls"][-1]]
    if all(last2) and D["chg"][-1] is not None and D["chg"][-2] is not None:
        kinds = {c for c in last2}
        what = ("short covering" if kinds == {"SC"} else "long buildup" if kinds == {"LB"} else "short buildup" if kinds == {"SB"} else "long unwinding" if kinds == {"LU"} else "mixed")
        out.append(dict(head=f"The last two sessions are {what}." if what != "mixed" else "The last two sessions are mixed.",
                        text=f"Price moved {derive.sg(D['chg'][-2], 1)}% and {derive.sg(D['chg'][-1], 1)}% while open interest changed {derive.sg(D['doi'][-2], 0)} and {derive.sg(D['doi'][-1], 0)} lots; "
                             f"delivered shares were {D['dq'][-2] / base_dq:.1f}× and {D['dq'][-1] / base_dq:.1f}× normal." if base_dq else ""))
    # the market
    fl = [D["fii"][i] for i in win if D["fii"][i] is not None]
    if fl:
        s_ = f"FIIs {'bought' if sum(fl) >= 0 else 'sold'} ₹{abs(sum(fl)):,.0f} cr of cash shares over {len(fl)} sessions"
        if D["fii_stk"][-1] is not None:
            s_ += f" and their net stock-futures position was {derive.sg(D['fii_stk'][-1] / 1e5, 2)} lakh contracts"
        vx = [D["vix"][i] for i in (D["win0"], D["n"] - 1) if D["vix"][i] is not None]
        if len(vx) == 2:
            s_ += f"; the VIX went from {vx[0]:.1f} to {vx[1]:.1f}"
        out.append(dict(head="The market around it.", text=s_ + "."))
    # deals
    if S.get("deals_n"):
        out.append(dict(head="Named deals.", text=f"{S['deals_n']} bulk or block deal{'s' if S['deals_n'] != 1 else ''} in the window; institutions net {derive.sg(S['deals_buy_cr'] - S['deals_sell_cr'], 1)} ₹ cr."))
    else:
        out.append(dict(head="No named deals.", text="No bulk or block deals in the window, so no institution is visible by name. Quarterly stakes are background only (Plan and agents tab)."))
    return out


def _indicator_rows(D: dict) -> list[dict]:
    ind = D.get("ind") or {}
    if not ind:
        return []
    c = D["c"][-1]
    cols = [-1, -2, -3, -4, -9] if D["n"] >= 9 else list(range(-1, -D["n"] - 1, -1))[:5]
    heads = [d_short(D["dates"][k]) for k in cols]

    def line(name, key, read_fn, fmt=fnum):
        v = ind[key]
        return dict(name=name, group="", cells=[fmt(v[k]) for k in cols], read=read_fn(v))

    def trend_read(v):
        ch = pct(v[-1], v[-6]) if len(v) > 5 and v[-6] else None
        rel = pct(c, v[-1])
        return f"{'Rising' if ch and ch > 0 else 'Falling'} ({derive.sg(ch, 1)}% over 5 sessions); the close is {abs(rel):.1f}% {'above' if rel >= 0 else 'below'} it."
    rows = [line("10-day EMA", "close_10_ema", trend_read), line("50-day SMA", "close_50_sma", trend_read), line("200-day SMA", "close_200_sma", trend_read)]
    for r_, g_ in zip(rows, ("trend", "trend", "trend")):
        r_["group"] = g_
    m, ms, mh = ind["macd"], ind["macds"], ind["macdh"]
    rows.append(dict(name="MACD (histogram)", group="momentum", cells=[f"{fnum(m[k])} ({derive.sg(mh[k], 2)})" for k in cols],
                     read=f"The line is {'above' if m[-1] > 0 else 'below'} zero and {'above' if m[-1] > ms[-1] else 'below'} its signal ({fnum(ms[-1])}); the histogram is {'widening' if abs(mh[-1]) > abs(mh[-2]) else 'narrowing'}."))
    r = ind["rsi"]
    lo_i = min(range(len(r)), key=lambda i: r[i])
    rows.append(dict(name="RSI (14)", group="momentum", cells=[fnum(r[k]) for k in cols],
                     read=f"{'Overbought' if r[-1] > 70 else 'Oversold' if r[-1] < 30 else 'Neutral'}; low {r[lo_i]:.1f} on {d_short(D['dates'][lo_i])} in view."))
    b = ind["boll_ub"]
    rows.append(dict(name="Bollinger upper", group="volatility", cells=[fnum(b[k]) for k in cols],
                     read=f"The close is {abs(pct(c, b[-1])):.1f}% {'above' if c > b[-1] else 'below'} the upper band; the band is {'rising' if b[-1] > b[-6] else 'falling'}. Middle {fnum(ind['boll'][-1])}, lower {fnum(ind['boll_lb'][-1])}."))
    a = ind["atr"]
    rows.append(dict(name="ATR (14)", group="volatility", cells=[fnum(a[k]) for k in cols], read=f"{100 * a[-1] / c:.1f}% of price; {'up' if a[-1] > a[-6] else 'down'} from {a[-6]:.2f} five sessions ago."))
    w = ind["vwma"]
    rows.append(dict(name="VWMA (14)", group="volume", cells=[fnum(w[k]) for k in cols], read=f"The close is {abs(pct(c, w[-1])):.1f}% {'above' if c >= w[-1] else 'below'} the volume-weighted average."))
    for r_ in rows:
        r_["heads"] = heads
    return rows


def _tables(D: dict, rows: int) -> dict:
    k = D["n"]
    ids = list(range(max(0, k - rows), k))
    cons = sorted(D["contracts"].items(), key=lambda kv: kv[1]["exp"])
    live = [(n, v) for n, v in cons if v["exp"] >= D["last"]][:2]
    cash = []
    for i in ids:
        chg, base = D["chg"][i], D["base"]
        cash.append(dict(date=D["dates"][i], label=d_label(D["dates"][i]), o=D["o"][i], h=D["h"][i], l=D["l"][i], c=D["c"][i], chg=chg, vwap=D["vwap"][i], vol=D["vol"][i] / 1e5,
                         vx=(D["vol"][i] / D["vol50"][i]) if D["vol50"][i] else None, dq=D["dq"][i] / 1e5, dp=D["dp"][i], dx=(D["dq"][i] / base["dq"]) if base["dq"] else None,
                         vn=(chg - D["nifty_chg"][i]) if chg is not None and D["nifty_chg"][i] is not None else None,
                         vs=(chg - D["sector_chg"][i]) if chg is not None and D["sector_chg"][i] is not None else None))
    fut = []
    for i in ids:
        fut.append(dict(date=D["dates"][i], label=d_label(D["dates"][i]), legs=[dict(name=n, close=v["close"][i], basis=v["basis"][i], oi=v["oi"][i], doi=v["doi"][i], vol=v["vol"][i]) for n, v in live],
                        oi_all=D["oi_all"][i], oi_chg=D["oi_chg_pct"][i], fvol=D["fvol"][i], doi=D["doi"][i], nxt=D["nxt_share"][i], cls=D["cls"][i]))
    mkt = []
    for i in ids:
        mkt.append(dict(date=D["dates"][i], label=d_label(D["dates"][i]), nifty=D["nifty"][i], nifty_chg=D["nifty_chg"][i], sector=D["sector"][i], sector_chg=D["sector_chg"][i], vix=D["vix"][i],
                        fii=D["fii"][i], dii=D["dii"][i], fii_stk=None if D["fii_stk"][i] is None else D["fii_stk"][i] / 1e5, fii_idx=None if D["fii_idx"][i] is None else D["fii_idx"][i] / 1e5,
                        ls=D["fii_ls"][i], br={kk: D["br"][kk][i] for kk in D["br"]}))
    return dict(cash=cash, fut=fut, mkt=mkt, legs=[(n, v["exp"]) for n, v in live])


def tiles(D: dict, S: dict, P: dict, trend: dict) -> list[dict]:
    c, chg = D["c"][-1], D["chg"][-1]
    out = [dict(label="Last close", value=fnum(c), sub=f"{sg(chg, 2)}% on {fnum(D['pc'][-1])}", tone="pos" if (chg or 0) >= 0 else "neg",
                detail=f"{d_label(D['dates'][-1])}. NSE final close; today's live quote is not stored.")]
    if S.get("enough") and S.get("chg2w") is not None:
        out.append(dict(label=f"Last {S['window']} sessions", value=f"{sg(S['chg2w'], 1)}%", tone="pos" if S["chg2w"] >= 0 else "neg",
                        sub=f"Nifty {sg(S['nifty2w'], 1)}%" + (f", sector {sg(S['sector2w'], 1)}%" if S.get("sector2w") is not None else ""),
                        detail=f"{abs(S['rel_nifty']):.1f} points {'ahead of' if S['rel_nifty'] >= 0 else 'behind'} Nifty. {S['up_days']} of {S['window']} sessions closed up."))
        own = S.get("own") or {}
        extra = (f" Old fixed rules: {S['score_legacy']:+d}." if S.get("score_legacy") not in (None, S["score"]) and derive.CALIBRATED else "")
        if own.get("pct") is not None:
            extra += f" Delivery {own['x250']:.2f}× its year's typical 10-day average ({history.ordinal(own['pct'])} percentile)."
        zeros = [k for k, v in zip(("Futures flow", "Delivery", "vs Nifty", "Up/down delivery", "Backed buildup", "Named deals"), S["parts"].values()) if v == 0]
        out.append(dict(label="Money-flow score", value=f"{S['score']:+d} of 6" if S["score"] else "0 of 6", pips=[v for v in S["parts"].values()],
                        detail={"in": "Money in.", "out": "Money out.", "mixed": "Mixed."}[S["money"]] + (" " + ", ".join(zeros) + " scored 0." if zeros else "") + extra))
    else:
        out.append(dict(label="Money-flow score", value="—", detail="Needs 10 sessions in the window and 10 before it."))
    own = S.get("own") or {}
    hist = (f" Own history: {own['n_hist']} sessions" + (f" since the {d_short(own['since'])} split or bonus" if own.get("since") else "") + "." if own.get("n_hist") else " Own history is not loaded.")
    out.append(dict(label="Stored for this stock", value=f"{D['n']} sessions", sub=f"{d_short(D['dates'][0])} to {d_short(D['dates'][-1])}",
                    detail=f"The agents read the last {D['n'] - D['win0']} against the {D['base']['n']} before." + hist))
    return out


STAKE_QUARTERS = 8


def stakes(symbol: str) -> dict:
    """FII, DII and promoter holdings from the quarterly shareholding filings the app already holds, labelled with their quarter: the latest, its change over
    1, 4 and 8 quarters, and the path (oldest first), so one quarter's blip is not read as a trend."""
    rows = []
    try:
        from app.db import get_market_conn
        with get_market_conn() as m:
            rows = [dict(r) for r in m.execute("SELECT period_end_date, fii_pct, dii_pct, promoter_pct FROM quarterly_data WHERE symbol = ? AND (fii_pct IS NOT NULL OR dii_pct IS NOT NULL) "
                                                 "ORDER BY period_end_date DESC LIMIT ?", (f"NSE:{symbol}", STAKE_QUARTERS))]
    except Exception:  # noqa: BLE001
        pass
    if not rows:
        return {}
    out = dict(rows=[], latest=rows[0]["period_end_date"], n=len(rows), oldest=rows[-1]["period_end_date"])

    def back(vals, k):       # change against k quarters earlier, only when that quarter is on file
        return (vals[0] - vals[k]) if len(vals) > k and vals[k] is not None else None
    for key, name in (("fii_pct", "Foreign institutions (FPI)"), ("dii_pct", "Domestic institutions (DII)"), ("promoter_pct", "Promoter group")):
        vals = [r[key] for r in rows]
        if vals[0] is None:
            continue
        path = [v for v in vals[::-1] if v is not None]
        out["rows"].append(dict(name=name, now=vals[0], d1=back(vals, 1), d4=back(vals, 4), d8=back(vals, len(rows) - 1) if len(rows) >= 6 else None, lo=min(path), hi=max(path),
                                path=path, spans=len(rows) - 1))
    out["periods"] = [r["period_end_date"] for r in rows[:3]]
    return out


def stock_page(conn, symbol: str, tab: str = "data", rows: int | str = 10) -> dict | None:
    """The stock's page, or None when it is not an F&O stock in the stored data (cash rows are kept for every listed stock, but the tracker is for futures)."""
    if symbol not in derive.fno_symbols(conn):
        return None
    tr = conn.execute("SELECT * FROM tracked WHERE symbol = ?", (symbol,)).fetchone()
    tracked = dict(tr) if tr else None
    nm = derive.market_names([symbol]).get(symbol, {})
    avail = set(derive.index_names(conn))
    sector_index = (tracked or {}).get("sector_index") or derive.guess_sector_index(nm.get("name"), nm.get("sector"), avail)
    # the charts show the last SHOWN sessions, or every session since TRACK_FROM when that is more, so the count from that day never rolls off
    since_n = sum(1 for d in derive.sessions(conn) if d >= derive.TRACK_FROM)
    D = derive.stock_series(conn, symbol, n=max(derive.SHOWN, since_n), sector_index=sector_index)
    if not D:
        return None
    S = derive.summary(D, conn, symbol)
    trend = derive.trend(conn, symbol)
    G = derive.gates(conn, symbol)
    P = planmod.get_plan(conn, symbol)
    name = (tracked or {}).get("name") or derive.pretty_name(nm.get("name"), symbol)
    since_rows = sum(1 for d in D["dates"] if d >= derive.TRACK_FROM)   # the "since" view: every stored session from TRACK_FROM
    near_exp = min((v["exp"] for v in D["contracts"].values() if v["exp"] >= D["last"]), default=None)
    chips = []
    if trend.get("stage"):
        st = trend["stage"]
        chips.append(dict(text=f"Stage {st}" + (" · counter-trend" if st.startswith("4") else ""), tone="neg" if st.startswith("4") else "pos" if st.startswith("2") else "neutral"))
    if S.get("score") is not None:
        chips.append(dict(text=f"Flow score {S['score']:+d}" if S["score"] else "Flow score 0", tone="pos" if S["score"] >= 2 else "neg" if S["score"] <= -2 else "neutral"))
        s5 = derive.score_short(D)
        if s5 is not None:
            chips.append(dict(text=f"5-session score {s5:+d}" if s5 else "5-session score 0", tone="pos" if s5 >= 3 else "neg" if s5 <= -3 else "neutral"))
        fl = streak.label(streak.streaks(conn, D["last"]).get(symbol), S["score"])
        if fl:
            chips.append(dict(text=fl, tone="pos"))
    bucket = bucketmod.classify(conn).get(symbol)
    if bucket:
        chips.append(dict(text={"open": "Open", "buy": "Buy plan", "potential": "Potential", "watching": "Watching"}[bucket], tone="accent"))
    if G["ban_known"]:
        chips.append(dict(text="IN the F&O ban" if G["banned"] else "Not in F&O ban", tone="neg" if G["banned"] else "neutral"))
    if G["mwpl"] is not None:
        chips.append(dict(text=f"MWPL {G['mwpl']:.1f}%", tone="neg" if G["mwpl"] >= 85 else "neutral"))
    if S.get("fno_since"):
        chips.append(dict(text=f"In F&O since {d_short(S['fno_since'])}", tone="accent"))
    page = dict(
        symbol=symbol, name=name, sector=nm.get("sector"), sector_index=sector_index, lot=D["lot"], tracked=tracked, bucket=bucket, chips=chips,
        D=D, S=S, trend=trend, gates_raw=G, plan=P, tab=tab, rows=rows, since_rows=since_rows, track_from=derive.TRACK_FROM, near_exp=near_exp, last=D["last"], last_label=d_label(D["last"]), status=status_line(conn),
        tiles=tiles(D, S, P, trend), index_names=derive.index_names(conn), settings=planmod.settings(conn))
    if tab == "plan":
        page.update(plan_tab(conn, symbol, D, S, trend, G, P))
    else:
        page.update(panels=charts.build(D, S), tips=charts.day_tips(D), tables=_tables(D, since_rows if rows == "all" else rows), indicators=_indicator_rows(D), story=_story(D, S))
    return page


# ------------------------------------------------------------------------------------------------------------------------ the Plan and agents tab
def plan_tab(conn, symbol: str, D: dict, S: dict, trend: dict, G: dict, P: dict) -> dict:
    last = D["last"]
    triggers = planmod.evaluate(P["triggers"], D, S, G)
    gates = planmod.standard_gates(conn, symbol, D, G)
    st = planmod.settings(conn)
    risk = planmod.risk_per_lot(P["levels"], D["lot"]) if P["levels"] else None
    sizing = None
    if risk:
        sizing = dict(per_lot_lo=risk["min"], per_lot_hi=risk["max"], entries=risk["entries"], budget=st["budget"],
                      pct_lo=100 * risk["min"] / st["budget"], pct_hi=100 * risk["max"] / st["budget"], lots_at_max=planmod.lots_for(st["max_loss"], risk["max"]), max_loss=st["max_loss"])
    # price ladder: the plan's levels and the trend's, nearest the close first
    c = D["c"][-1]
    ladder = [dict(price=x["price"], label=f"{planmod.LEVEL_NAMES[x['kind']]}: {x['label']}" if x["label"] != planmod.LEVEL_NAMES[x["kind"]] else x["label"], kind="plan", level=x["kind"]) for x in P["levels"]]
    for key, label in (("hi52", "52-week high"), ("dma200", "200-day average"), ("wma30", "30-week average"), ("dma50", "50-day average"), ("dma20", "20-day average"), ("ema10", "10-day average"), ("lo52", "52-week low")):
        if trend.get(key):
            ladder.append(dict(price=trend[key], label=label + (" (falling)" if key == "wma30" and (trend.get("wma30_slope") or 0) < -0.5 else " (rising)" if key == "wma30" and (trend.get("wma30_slope") or 0) > 0.5 else ""), kind="trend", level=""))
    ladder.append(dict(price=c, label=f"Last close ({d_label(last)})", kind="now", level=""))
    ladder.sort(key=lambda x: -x["price"])
    for x in ladder:
        x["dist"] = pct(x["price"], c)
    cons = sorted(D["contracts"].items(), key=lambda kv: kv[1]["exp"])
    live = [(n, v) for n, v in cons if v["exp"] >= last]
    tot = D["oi_all"][-1] or 0
    contracts = [dict(name=n, exp=v["exp"], exp_label=d_label(v["exp"]), days=(date.fromisoformat(v["exp"]) - date.fromisoformat(last)).days, close=v["close"][-1], basis=v["basis"][-1],
                      share=(100 * v["oi"][-1] / tot) if tot and v["oi"][-1] else None, oi=v["oi"][-1]) for n, v in live]
    f = S.get("flow_days") or {}
    fl = S.get("flow") or {}
    window_flow = (f"fresh longs {fl['LB']:,.0f} lots over {f['LB']} days, short covering {fl['SC']:,.0f} over {f['SC']}, fresh shorts {fl['SB']:,.0f} over {f['SB']}, "
                   f"long unwinding {fl['LU']:,.0f} over {f['LU']}" if f else None)
    rolls = []
    for n, v in cons:      # rollover: the share of all-month OI that sat in later months at each expiry-day close
        if v["exp"] in D["dates"]:
            i = D["dates"].index(v["exp"])
            tt = D["oi_all"][i]
            if tt:
                rolls.append((n, v["exp"], 100 * (1 - (v["oi"][i] or 0) / tt)))
    fills = [dict(r) for r in conn.execute("SELECT * FROM fill WHERE symbol = ? ORDER BY date DESC, id DESC", (symbol,))]
    pos = position(fills, D["lot"], c)
    deals = [dict(r) for r in conn.execute("SELECT * FROM deal WHERE symbol = ? ORDER BY date DESC LIMIT 12", (symbol,))]
    events = upcoming(conn, symbol, last, G)
    return dict(triggers=triggers, gates=gates, sizing=sizing, ladder=ladder, contracts=contracts, window_flow=window_flow, rolls=rolls[-2:], fills=fills, position=pos, deals=deals, events=events,
                stakes=stakes(symbol), plan_levels_text=planmod.levels_text(P["levels"]), plan_triggers_text=planmod.triggers_text(P["triggers"]), plan_chart=plan_chart(D, P["levels"], trend),
                runs=[dict(r) for r in conn.execute("SELECT * FROM agent_run WHERE symbol = ? ORDER BY started_at DESC LIMIT 6", (symbol,))], statuses=planmod.STATUSES, check_types=planmod.CHECKS)


def position(fills: list[dict], lot: int, close: float) -> dict | None:
    """Lots, average price and open result from the fills the user logged by hand (buys add, sells reduce at the average)."""
    lots, cost = 0, 0.0
    for f in sorted((x for x in fills if x["kind"] in ("buy", "sell") and x["lots"] and x["price"]), key=lambda x: (x["date"], x["id"])):
        if f["kind"] == "buy":
            cost += f["lots"] * f["price"]
            lots += f["lots"]
        elif lots:
            avg = cost / lots
            take = min(f["lots"], lots)
            cost -= take * avg
            lots -= take
    if lots <= 0:
        return None
    avg = cost / lots
    return dict(lots=lots, avg=avg, pnl=(close - avg) * lots * lot, pct=pct(close, avg))


def upcoming(conn, symbol: str, last: str, G: dict) -> list[dict]:
    out = []
    if G.get("next_results"):
        out.append(dict(date=G["next_results"], label=d_label(G["next_results"]), text="Results (board meeting)"))
    for r in conn.execute("SELECT MIN(expiry) AS e FROM fut_day WHERE symbol = ? AND date = ? AND expiry > ?", (symbol, last, last)):
        if r["e"]:
            out.append(dict(date=r["e"], label=d_label(r["e"]), text=f"{date.fromisoformat(r['e']):%B} F&O expiry"))
    for r in conn.execute("SELECT date, event FROM calendar WHERE date > ? ORDER BY date LIMIT 4", (last,)):
        out.append(dict(date=r["date"], label=d_label(r["date"]), text=r["event"]))
    for r in conn.execute("SELECT date, title, text FROM event WHERE symbol = ? AND kind = 'action' AND date > ? ORDER BY date LIMIT 3", (symbol, last)):
        out.append(dict(date=r["date"], label=d_label(r["date"]), text=r["title"]))
    return sorted(out, key=lambda x: x["date"])


def plan_chart(D: dict, levels: list[dict], trend: dict) -> str | None:
    """The window's price bars against the plan's levels, as a small inline SVG."""
    w0 = D["win0"]
    idx = [i for i in range(w0, D["n"]) if D["h"][i] is not None]
    if not idx:
        return None
    lv = [x for x in levels if x["kind"] in ("buy", "stop", "target", "confirm")]
    vals = [D["h"][i] for i in idx] + [D["l"][i] for i in idx] + [x["price"] for x in lv] + ([trend["dma200"]] if trend.get("dma200") else [])
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.06
    lo, hi = lo - pad, hi + pad
    W, H, X0, X1, T, B = 640, 340, 58, 420, 14, 40
    Y = lambda v: T + (hi - v) / (hi - lo) * (H - T - B)
    slot = (X1 - X0) / len(idx)
    out = [f'<svg viewBox="0 0 {W} {H}" class="fut-svg fut-plan-svg" role="img" aria-label="Price bars for the last {len(idx)} sessions against the plan levels">']
    for t in charts.nice_ticks(lo, hi, 5):
        out.append(f'<line x1="{X0}" y1="{Y(t):.1f}" x2="{X1}" y2="{Y(t):.1f}" class="s-grid" stroke-width="1"/><text x="{X0 - 6}" y="{Y(t) + 3.5:.1f}" text-anchor="end" class="f-mut" font-size="11.5">{t:,.0f}</text>')
    buys = [x["price"] for x in lv if x["kind"] == "buy"]
    stops = [x["price"] for x in lv if x["kind"] == "stop"]
    if len(buys) > 1:
        out.append(f'<rect x="{X0}" y="{Y(max(buys)):.1f}" width="{X1 - X0}" height="{max(Y(min(buys)) - Y(max(buys)), 1):.1f}" class="f-pos" fill-opacity="0.10"/>')
    kinds = {"buy": ("pos", "Buy"), "stop": ("neg", "Stop"), "target": ("st", "Target"), "confirm": ("acc", "Confirm above")}
    placed: list[float] = []
    for x in sorted(lv, key=lambda x: -x["price"]):
        cls, nm = kinds[x["kind"]]
        y = Y(x["price"])
        out.append(f'<line x1="{X0}" y1="{y:.1f}" x2="{X1}" y2="{y:.1f}" class="s-{cls}" stroke-width="1.3" stroke-dasharray="5 3"/>')
        ty = y + 3.5
        while any(abs(ty - q) < 13 for q in placed):      # keep labels from sitting on one another
            ty += 13
        placed.append(ty)
        out.append(f'<text x="{X1 + 6}" y="{ty:.1f}" class="f-{cls}" font-size="12">{nm} {x["price"]:,.2f}</text>')
    if trend.get("dma200"):
        y = Y(trend["dma200"])
        out.append(f'<line x1="{X0}" y1="{y:.1f}" x2="{X1}" y2="{y:.1f}" class="s-mut" stroke-width="1.3" stroke-dasharray="4 3"/><text x="{X1 + 6}" y="{y + 3.5:.1f}" class="f-mut" font-size="12">200-day {trend["dma200"]:,.0f}</text>')
    for k, i in enumerate(idx):
        x = X0 + slot * (k + 0.5)
        up = (D["c"][i] or 0) >= (D["pc"][i] or D["o"][i])
        cls = "pos" if up else "neg"
        out.append(f'<g class="s-{cls}" stroke-width="2.4"><line x1="{x:.1f}" y1="{Y(D["h"][i]):.1f}" x2="{x:.1f}" y2="{Y(D["l"][i]):.1f}"/>'
                   f'<line x1="{x - 6:.1f}" y1="{Y(D["o"][i]):.1f}" x2="{x:.1f}" y2="{Y(D["o"][i]):.1f}"/><line x1="{x:.1f}" y1="{Y(D["c"][i]):.1f}" x2="{x + 6:.1f}" y2="{Y(D["c"][i]):.1f}"/></g>')
        out.append(f'<text x="{x:.1f}" y="{H - 14}" text-anchor="middle" class="f-mut" font-size="10.5">{d_short(D["dates"][i])}</text>')
    out.append("</svg>")
    return "".join(out)
