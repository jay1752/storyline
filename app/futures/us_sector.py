"""US sector rotation (Platform admin, local only): the India tab's price half for the US market.

Sectors are the 11 GICS sectors, each measured by its SPDR sector fund against SPY (dividends included on both sides); members are the S&P 500
list. The runs, phases, triggers and back-test cards come from the same engine as the India tab (sector_bt). There is no delivery, stock-futures
or foreign-flow data for the US, so the only "money" reading here is breadth.

    us_index_hist     daily closes of SPY and the sector funds (Yahoo, adjusted), replaced whole on every refresh
    us_sector_stock   the S&P 500 members with their GICS sector (Wikipedia's list), refreshed weekly
    meta us_sector_bt the stored back-test document
Stock prices and fundamentals are read from the app's own tables in market.db (price_history, stock_metrics, quarterly_data, us_annual)."""
from __future__ import annotations

import io
import json
import logging
import os
import threading
import warnings
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.futures import sector2_views as S2
from app.futures import sector_bt, sector_calc, store

logger = logging.getLogger(__name__)

BENCH = "S&P 500"
FUNDS = {"Information Technology": "XLK", "Financials": "XLF", "Health Care": "XLV", "Consumer Discretionary": "XLY", "Consumer Staples": "XLP",
         "Energy": "XLE", "Industrials": "XLI", "Materials": "XLB", "Utilities": "XLU", "Real Estate": "XLRE", "Communication Services": "XLC"}
WINDOWS = dict(w1=5, m1=21, m3=63, m6=126, y1=252)
MEMBERS_EVERY_DAYS = 7
SCHEMA = """
CREATE TABLE IF NOT EXISTS us_index_hist (name TEXT NOT NULL, date TEXT NOT NULL, close REAL, PRIMARY KEY (name, date));
CREATE TABLE IF NOT EXISTS us_sector_stock (symbol TEXT PRIMARY KEY, name TEXT, sector TEXT, sub TEXT);
"""
_lock = threading.Lock()
_cache: dict = {}


def _ensure(conn) -> None:
    conn.executescript(SCHEMA)


def full(sym: str) -> str:
    """market.db's key for a US ticker: every US stock there is stored as NASDAQ:<ticker>, share classes with a dash."""
    return "NASDAQ:" + sym.replace(".", "-")


# ---------------------------------------------------------------------------------------------------------------- fetching
def fetch(conn, progress=None) -> int:
    """Sector fund and SPY history from Yahoo, and the S&P 500 list when it is a week old. Returns the rows written."""
    import requests
    import yfinance as yf

    _ensure(conn)
    tick = {"SPY": BENCH, **{v: k for k, v in FUNDS.items()}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = yf.download(list(tick), period="max", auto_adjust=True, progress=False, threads=False)["Close"]
    rows = [(tick[t], d.strftime("%Y-%m-%d"), round(float(c), 4)) for t in df.columns for d, c in df[t].items() if c == c and c > 0]
    if len({r[0] for r in rows}) < len(tick) - 1:
        raise RuntimeError("Yahoo returned too few of the sector funds; keeping the stored history")
    conn.execute("DELETE FROM us_index_hist")
    conn.executemany("INSERT INTO us_index_hist (name, date, close) VALUES (?,?,?)", rows)
    store.set_meta(conn, "us_sector_fetched", datetime.now(timezone.utc).isoformat())
    n = len(rows)
    at = store.get_meta(conn, "us_sector_members_at")
    stale = not at or (datetime.now(timezone.utc) - datetime.fromisoformat(at)).days >= MEMBERS_EVERY_DAYS
    if stale:
        try:
            r = requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", headers={"User-Agent": "Mozilla/5.0 (compatible; sector-list)"}, timeout=30)
            r.raise_for_status()
            t = pd.read_html(io.StringIO(r.text))[0]
            mem = [(str(x["Symbol"]).strip(), str(x["Security"]).strip(), str(x["GICS Sector"]).strip(), str(x["GICS Sub-Industry"]).strip()) for _, x in t.iterrows()]
            if len(mem) > 450 and {m[2] for m in mem} <= set(FUNDS):
                conn.execute("DELETE FROM us_sector_stock")
                conn.executemany("INSERT OR REPLACE INTO us_sector_stock (symbol, name, sector, sub) VALUES (?,?,?,?)", mem)
                store.set_meta(conn, "us_sector_members_at", datetime.now(timezone.utc).isoformat())
                n += len(mem)
            else:
                logger.warning("us_sector: the S&P 500 list looked wrong (%s rows); kept the stored one", len(mem))
        except Exception as e:  # noqa: BLE001 - the list changes rarely; the stored one will do
            logger.warning("us_sector: S&P 500 list not refreshed: %s", e)
    conn.commit()
    if progress:
        progress(f"US sector funds: {n} rows")
    return n


# ---------------------------------------------------------------------------------------------------------------- back-tests
def _hist(conn) -> pd.DataFrame:
    ih = pd.read_sql_query("SELECT name, date, close FROM us_index_hist", conn)
    return ih.pivot(index="date", columns="name", values="close").sort_index() if not ih.empty else pd.DataFrame()


def compute(conn) -> dict:
    h = _hist(conn)
    if h.empty or BENCH not in h.columns:
        return {}
    bench = h[BENCH].dropna()
    D = {name: sector_bt._analyse(name, h[name].dropna(), bench) for name in FUNDS if name in h.columns and h[name].notna().sum() > 300}
    cards = sector_bt._cards(D, h, bench, pool_names=list(FUNDS))
    groups = {sector_calc.slug(name): dict({a: b for a, b in g.items() if a != "_i"}, name=name, fund=FUNDS[name]) for name, g in D.items()}
    return dict(asof=h.index[-1], th=round(sector_bt.TH * 100), bar=round(sector_bt.BAR * 100), split=sector_bt.SPLIT, groups=groups, cards=cards)


def refresh(conn, do_fetch: bool = True, progress=None) -> int:
    """The nightly step: fetch, then recompute and store the back-test document. Returns the rows fetched."""
    n = fetch(conn, progress) if do_fetch else 0
    v = compute(conn)
    if v:
        v["computed"] = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M")
        store.set_meta(conn, "us_sector_bt", json.dumps(v, default=sector_bt._js))
        conn.commit()
    with _lock:
        _cache.clear()
    return n


def load(conn) -> dict:
    _ensure(conn)
    raw = store.get_meta(conn, "us_sector_bt")
    return json.loads(raw) if raw else {}


# ---------------------------------------------------------------------------------------------------------------- today's readings
def _prices(m, syms: list[str]) -> pd.DataFrame:
    """Last 262 sessions of closes for these tickers, one column each (market.db price_history)."""
    if not syms:
        return pd.DataFrame()
    keys = [full(s) for s in syms]
    cut = m.execute("SELECT MIN(date) FROM (SELECT DISTINCT date FROM price_history WHERE symbol = ? ORDER BY date DESC LIMIT 262)", (full("AAPL"),)).fetchone()[0]
    out = []
    for i in range(0, len(keys), 400):
        part = keys[i:i + 400]
        out.append(pd.read_sql_query(f"SELECT symbol, date, close FROM price_history WHERE date >= ? AND close > 0 AND symbol IN ({','.join('?' * len(part))})", m, params=[cut, *part]))
    df = pd.concat(out)
    P = df.pivot(index="date", columns="symbol", values="close").sort_index()
    P.columns = [c.split(":", 1)[1].replace("-", ".") if c.split(":", 1)[1].replace("-", ".") in syms else c.split(":", 1)[1] for c in P.columns]
    return P


def _line_facts(c: pd.Series) -> dict:
    c = c.dropna()
    if len(c) < 30:
        return {}
    v = c.values
    jump = next((i for i in range(len(v) - 1, 0, -1) if abs(v[i] / v[i - 1] - 1) > 0.4), None)     # a split left unadjusted
    use = v[jump:] if jump else v
    last = use[-1]
    f = dict(split=bool(jump), last=float(last), off_hi=float((last / use.max() - 1) * 100), hi=bool(len(use) > 200 and last >= use.max()), lo=bool(len(use) > 200 and last <= use.min()))
    for k, n in (("m1", 21), ("m3", 63), ("m6", 126), ("y1", 252)):
        f[k] = float((last / use[-n - 1] - 1) * 100) if len(use) > n else None
    for n in (50, 100, 200):
        f[f"d{n}"] = float((last / use[-n:].mean() - 1) * 100) if len(use) >= n else None
    return f


def _fundamentals(m, sym: str) -> dict:
    k, f = full(sym), {}
    sm = m.execute("SELECT roce, pe, pe_low, pe_high, mcap FROM stock_metrics WHERE symbol = ?", (k,)).fetchone()
    if sm:
        f.update(roce=sm["roce"], pe=sm["pe"], pe_low=sm["pe_low"], pe_high=sm["pe_high"], mcap=sm["mcap"])
    ann = [r[0] / (r[1] - r[2]) * 100 for r in m.execute("SELECT operating_profit_m, assets_m, current_liabilities_m FROM us_annual WHERE symbol = ? AND operating_profit_m IS NOT NULL "
                                                         "AND assets_m IS NOT NULL ORDER BY period_end_date DESC LIMIT 3", (k,)) if r[1] - (r[2] or 0) > 0 and r[2] is not None]
    if ann:
        f["roce_avg"], f["roce_n"] = sum(ann) / len(ann), len(ann)
        f.setdefault("roce", None)
    q = [r[0] for r in m.execute("SELECT revenue_growth_pct FROM quarterly_data WHERE symbol = ? AND quarter_label NOT LIKE '%annual%' AND revenue_growth_pct IS NOT NULL "
                                 "ORDER BY period_end_date DESC LIMIT 5", (k,))]
    if q:
        f["sales_q"], f["sales_avg"] = q[0], (sum(q[1:]) / len(q[1:]) if len(q) > 1 else None)
    return f


def build(conn) -> dict:
    """Every sector's readings for the latest session, cached until the stored data changes."""
    from app.db import get_market_conn
    _ensure(conn)
    sig = (store.get_meta(conn, "us_sector_fetched"), store.get_meta(conn, "us_sector_members_at"))
    with _lock:
        if _cache.get("sig") == sig and _cache.get("v"):
            return _cache["v"]
    h = _hist(conn)
    if h.empty or BENCH not in h.columns:
        return dict(empty=True)
    mem = [dict(r) for r in conn.execute("SELECT symbol, name, sector, sub FROM us_sector_stock")]
    with get_market_conn() as m:
        P = _prices(m, [x["symbol"] for x in mem])
        caps = {r["symbol"].split(":", 1)[1].replace("-", "."): r["mcap"] for r in m.execute("SELECT symbol, mcap FROM stock_metrics WHERE market = 'US' AND mcap IS NOT NULL")}
        px_last = m.execute("SELECT MAX(date) FROM price_history WHERE symbol = ?", (full("AAPL"),)).fetchone()[0]
    facts = {s: _line_facts(P[s]) for s in P.columns}
    bench = h[BENCH].dropna()
    ret = lambda s, n: float((s.iloc[-1] / s.iloc[-n - 1] - 1) * 100) if len(s) > n else None  # noqa: E731
    bret = {k: ret(bench, n) for k, n in WINDOWS.items()}
    rows = []
    for name, fund in FUNDS.items():
        if name not in h.columns:
            continue
        s = h[name].dropna()
        ms = [x for x in mem if x["sector"] == name]
        fs = [facts[x["symbol"]] for x in ms if facts.get(x["symbol"])]
        pct = lambda k: (round(sum(1 for f in fs if f.get(k) is not None and f[k] > 0) / max(1, sum(1 for f in fs if f.get(k) is not None)) * 100) if fs else None)  # noqa: E731
        r = {k: ret(s, n) for k, n in WINDOWS.items()}
        rows.append(dict(key=sector_calc.slug(name), name=name, fund=fund, ret=r, rel={k: (r[k] - bret[k]) if r[k] is not None and bret[k] is not None else None for k in r},
                         n=len(ms), priced=len(fs), a50=pct("d50"), a200=pct("d200"), hi=sum(1 for f in fs if f.get("hi")), lo=sum(1 for f in fs if f.get("lo")),
                         cap=sum(caps.get(x["symbol"]) or 0 for x in ms)))
    tot = sum(r["cap"] for r in rows) or None
    for r in rows:
        r["w"] = r["cap"] / tot * 100 if tot else None
    for k in ("m1", "m6"):
        for i, r in enumerate(sorted(rows, key=lambda r: -(r["rel"][k] if r["rel"][k] is not None else -999))):
            r.setdefault("rank", {})[k] = i + 1
    allf = [f for f in facts.values() if f]
    market = dict(ret=bret, a50=round(sum(1 for f in allf if (f.get("d50") or 0) > 0) / max(1, len(allf)) * 100), a200=round(sum(1 for f in allf if (f.get("d200") or 0) > 0) / max(1, len(allf)) * 100),
                  hi=sum(1 for f in allf if f.get("hi")), lo=sum(1 for f in allf if f.get("lo")), n=len(allf))
    v = dict(rows=rows, market=market, last=h.index[-1], px_last=px_last, members=mem, facts=facts, caps=caps, n_members=len(mem))
    with _lock:
        _cache.update(sig=sig, v=v)
    return v


def _wrap(r: dict, G: dict, today: str) -> dict:
    b = G.get(r["key"]) or {}
    tone = "in" if (r["a50"] or 0) >= 60 else "out" if r["a50"] is not None and r["a50"] <= 40 else "flat"
    return dict(r=r, b=b, run=b.get("run"), typ=b.get("typ") or {}, w=S2.watch(b), line=S2.run_line(b, today), short=r["name"], t=dict(breadth=tone))


def _stock_row(sym: str, name: str, facts: dict, fund: dict, sec: dict | None, run: dict | None) -> dict:
    f = dict(facts or {}, **fund)
    sec_m1 = sec["ret"]["m1"] if sec else None
    return dict(symbol=sym, name=name, f=f, vs_sec=(f["m1"] - sec_m1) if sec_m1 is not None and f.get("m1") is not None else None,
                read=S2._read(f, run, sec_m1))


# ---------------------------------------------------------------------------------------------------------------- the page, the drill-down, the portfolio
def portfolio(conn, v: dict, board: dict, G: dict) -> dict | None:
    from app.db import DATA_DIR, get_market_conn
    path = os.path.join(str(DATA_DIR), "portfolio_holdings_us.json")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        snap = json.load(fh)
    hs = [h for h in snap.get("holdings") or [] if h.get("qty")]
    if not hs:
        return None
    sector_of = {x["symbol"]: x["sector"] for x in v["members"]}
    with get_market_conn() as m:
        P = _prices(m, [h["symbol"] for h in hs])
        rows = []
        for h in hs:
            sym = h["symbol"]
            lf = _line_facts(P[sym]) if sym in P.columns else {}
            price = lf.get("last") or h.get("price")
            if not price:
                continue
            sector = h.get("fund") or sector_of.get(sym) or h.get("sector")
            x = board.get(sector)
            cost = h["avg"] * h["qty"] if h.get("avg") else None
            val = price * h["qty"]
            row = _stock_row(sym, h.get("name") or sym, lf, {} if h.get("fund") else _fundamentals(m, sym), x["r"] if x else None, (x or {}).get("run"))
            if h.get("fund"):
                row["read"] = dict(text="Fund", tone="off", rank=8)
            rows.append(dict(row, qty=h["qty"], value=val, cost=cost, pl=(val - cost) if cost else None, pl_pct=((val / cost - 1) * 100) if cost else None,
                             sector=sector, fund=bool(h.get("fund")), in500=sym in sector_of, x=x))
    total = sum(r["value"] for r in rows)
    if not total:
        return None
    for r in rows:
        r["share"] = r["value"] / total * 100
    rows.sort(key=lambda r: -r["value"])
    by: dict = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r)
    sectors = []
    for name, rs in by.items():
        x = board.get(name)
        run = (x or {}).get("run")
        flag = "exit" if run and x["w"]["tone"] == "hit" and run["dir"] == "up" else "falling" if run and run["phase"] == "falling" else "fading" if run and run.get("fading") else None
        share = sum(r["share"] for r in rs)
        mk = x["r"]["w"] if x else None
        sectors.append(dict(name=name or "Not placed", key=x["r"]["key"] if x else None, x=x, run=run, share=share, value=sum(r["value"] for r in rs), mkt=mk,
                            tilt=(share - mk) if mk is not None else None, stocks=rs, flag=flag, fund=not x, pl=sum(r["pl"] for r in rs if r["pl"] is not None)))
    sectors.sort(key=lambda g: (g["fund"], -g["share"]))
    mix = []
    for key, name, _a, _b in S2.PHASES:
        sh = sum(g["share"] for g in sectors if g["run"] and g["run"]["phase"] == key)
        if sh:
            mix.append(dict(key=key, name=name, share=sh))
    rest = 100 - sum(x["share"] for x in mix)
    if rest > 0.05:
        mix.append(dict(key="none", name="Funds and unplaced", share=rest))
    sh = lambda f: sum(g["share"] for g in sectors if f(g))  # noqa: E731
    cost = sum(r["cost"] for r in rows if r["cost"])
    return dict(rows=rows, sectors=sectors, mix=mix, total=total, n=len(rows), n_stock=len([r for r in rows if not r["fund"]]), src=dict(asof=snap.get("asof"), sources=snap.get("sources"), note=snap.get("note")),
                ahead=sh(lambda g: g["run"] and g["run"]["dir"] == "up"), behind=sh(lambda g: g["run"] and g["run"]["phase"] == "falling"),
                turning=sh(lambda g: g["run"] and g["run"]["phase"] == "turning"), funds=sh(lambda g: g["fund"]), exits=[g for g in sectors if g["flag"] == "exit"],
                fading=[g for g in sectors if g["flag"] == "fading"], top=max([g for g in sectors if g["x"]] or sectors, key=lambda g: g["share"]),
                pl=sum(r["pl"] for r in rows if r["pl"] is not None), pl_pct=(sum(r["pl"] for r in rows if r["pl"] is not None) / cost * 100) if cost else None)


PAGES = [p for p in S2.PAGES if p[0] != "compare"]      # the US table on Today already carries every column there is


def page(conn, speed: str = "fut", page: str = "today", key: str = "", back: str = "today") -> dict:
    from urllib.parse import urlencode
    v = build(conn)
    bt = load(conn)
    page = page if page in ("today", "portfolio", "history", "sector") else "today"
    back = back if back in ("today", "portfolio", "history") else "today"
    if v.get("empty") or not bt:
        return dict(empty=True, mkt="us", page=page, pages=PAGES, q=lambda **kw: urlencode(dict(dict(mkt="us", page=page), **kw)))
    speed = "cash" if speed == "cash" else "fut"
    d = detail(conn, key) if page == "sector" and key else None
    if page == "sector" and not d:
        page = "today"
    q = lambda **kw: urlencode(dict(dict(mkt="us", page=page, speed=speed), **kw))  # noqa: E731
    G, today = bt.get("groups") or {}, v["last"]
    rows = sorted(v["rows"], key=lambda r: r["rank"]["m6" if speed == "cash" else "m1"])
    board = [_wrap(r, G, today) for r in rows]
    phases = []
    for key, name, tag, tip in S2.PHASES:
        items = sorted([x for x in board if x["run"] and x["run"]["phase"] == key], key=lambda x: -abs(x["run"]["now"]))
        phases.append(dict(key=key, name=name, tag=tag, tip=tip, items=items, n=len(items)))
    table = sorted(board, key=lambda x: (S2.ORDER.get((x["run"] or {}).get("phase"), 9), -((x["run"] or {}).get("now") or 0)))
    ups = sorted([x for x in board if x["run"] and x["run"]["dir"] == "up"], key=lambda x: -x["run"]["now"])
    dns = sorted([x for x in board if x["run"] and x["run"]["phase"] == "falling"], key=lambda x: x["run"]["now"])
    a50 = v["market"]["a50"]
    lead = "Money is hiding in a few sectors." if a50 < 40 else "Most sectors are rising together." if a50 > 60 else "Money is split between sectors."
    headline = dict(lead=lead, ups=[x["short"] for x in ups[:3]], dns=[x["short"] for x in dns[:3]], n_up=len(ups), n_dn=len([x for x in board if x["run"] and x["run"]["dir"] == "down"]),
                    n_turn=phases[3]["n"], n_fade=len([x for x in ups if x["run"].get("fading")]))
    cards = bt.get("cards") or {}
    playbook = sorted(board, key=lambda x: (0 if (x["b"].get("entry") and x["b"].get("exit")) else 1 if (x["b"].get("entry") or x["b"].get("exit")) else 2, x["r"]["name"]))
    return dict(mkt="us", page=page, pages=PAGES, back=back, d=d, q=q, alerts=S2.alerts(board, today), market=v["market"], last=v["last"], px_last=v["px_last"], n_members=v["n_members"], speed=speed, board=board, table=table, phases=phases, headline=headline, bt=bt, cards=cards,
                card_in=S2._card_rows(cards, "in"), card_out=S2._card_rows(cards, "out"), playbook=playbook, today=today,
                pf=portfolio(conn, v, {x["r"]["name"]: x for x in board}, G), members_at=(store.get_meta(conn, "us_sector_members_at") or "")[:10])


def detail(conn, key: str) -> dict | None:
    from app.db import get_market_conn
    v = build(conn)
    bt = load(conn)
    if v.get("empty") or not bt:
        return None
    r = next((x for x in v["rows"] if x["key"] == key), None)
    if not r:
        return None
    b = dict((bt.get("groups") or {}).get(key) or {})
    today, run = v["last"], b.get("run")
    with get_market_conn() as m:
        stocks = [_stock_row(x["symbol"], x["name"], v["facts"].get(x["symbol"]), _fundamentals(m, x["symbol"]), r, run) | dict(sub=x["sub"], cap=v["caps"].get(x["symbol"]))
                  for x in v["members"] if x["sector"] == r["name"]]
    tot = sum(s["cap"] or 0 for s in stocks) or None
    for s in stocks:
        s["w"] = (s["cap"] / tot * 100) if tot and s["cap"] else None
    stocks.sort(key=lambda s: -(s["w"] or 0))
    return dict(r=r, b=b, run=run, typ=b.get("typ") or {}, svg=S2.run_svg(b, today) if run else "", line=S2.run_line(b, today), w=S2.watch(b), today=today, stocks=stocks,
                tested_in=[t for t in b.get("tested") or [] if t["side"] == "in"], tested_out=[t for t in b.get("tested") or [] if t["side"] == "out"],
                bt=dict(th=bt.get("th"), bar=bt.get("bar"), computed=bt.get("computed"), asof=bt.get("asof")), day=lambda iso: S2._day(iso, today))
