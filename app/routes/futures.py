"""Platform admin -> Futures tracker. Local only: app/main.py includes this router, and app/routes/admin.py adds the tab, only when
app.futures.enabled() is true (FUTURES_TRACKER=1 in this machine's environment, never on an HTTPS deployment).

Everything under /admin/ is already gated to platform admins by AuthMiddleware. Nothing here places an order: the page logs fills the user enters by
hand, and its Run button starts the TradingAgents service through the existing admin proxy (app/routes/agents.py)."""
import re
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.db import get_market_conn
from app.futures import derive, history, plan as planmod, pull, sector2_views, sector_views, store, views
from app.templates_config import templates

router = APIRouter()

SYMBOL = re.compile(r"^[A-Z0-9&_\-]{1,20}$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SOURCE = "futures_tracker"

# --- helpers the templates use
templates.env.filters["fsg"] = lambda x, d=1: derive.sg(x, d)
templates.env.filters["fnum"] = lambda x, d=2: derive.fnum(x, d)
templates.env.filters["finr"] = planmod.inr
templates.env.filters["flabel"] = lambda iso, year=False: derive.d_label(iso, year) if iso else "—"
templates.env.filters["fshort"] = lambda iso: derive.d_short(iso) if iso else "—"
templates.env.filters["ftone"] = lambda x: "" if x is None or x == 0 else ("pos" if x > 0 else "neg")
templates.env.filters["fname"] = lambda c: derive.CLS_NAME.get(c or "", "")
templates.env.filters["ford"] = lambda p: history.ordinal(p) if p is not None else "—"
templates.env.globals.update(sec_heat=sector_views.heat, sec_spark=sector_views.spark, sec_flow_bar=sector_views.flow_bar, sec_bars=sector_views.bars)
templates.env.globals["fut_status_label"] = lambda key: planmod.STATUSES.get(key or "none", planmod.STATUSES["none"])


def _symbol(symbol: str) -> str:
    s = symbol.upper()
    if not SYMBOL.match(s):
        raise HTTPException(404, "No such stock")
    return s


def _back(symbol: str, tab: str = "plan", anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/admin/futures/{symbol}?tab={tab}{anchor}", status_code=303)


# ------------------------------------------------------------------------------------------------------------------------ pages
@router.get("/admin/tab/futures", response_class=HTMLResponse)
def tab(request: Request, scope: str = "all", q: str = Query("", max_length=40), sort: str = "score5"):
    with store.connect() as conn:
        v = views.list_page(conn, scope, q, sort)
    return templates.TemplateResponse("_admin_tab_futures.html", {"request": request, "v": v})


@router.get("/admin/futures-card/{key}", response_class=HTMLResponse)
def card_daily(request: Request, key: str, n: int = 30):
    """The daily record behind one card above the Futures tracker list (views.overview_daily)."""
    with store.connect() as conn:
        v = views.overview_daily(conn, key, n)
    if not v:
        raise HTTPException(404, "No such card")
    return templates.TemplateResponse("_futures_card_daily.html", {"request": request, "v": v})


@router.get("/admin/tab/sectors2", response_class=HTMLResponse)
def tab_sectors2(request: Request, mkt: str = "in", page: str = "today", key: str = Query("", max_length=80), back: str = "today",
                 grid: str = "industry", speed: str = "fut", cols: str = "price"):
    """Sector rotation, India and US behind one switch, as pages: Today, one sector, My portfolio, Compare, History
    (app/futures/sector2_views.py, us_sector.py, sector_bt.py)."""
    with store.connect() as conn:
        if mkt == "us":
            from app.futures import us_sector
            v = us_sector.page(conn, speed, page, key, back)
            return templates.TemplateResponse("_admin_tab_sectors_us.html", {"request": request, "v": v, "d": v.get("d")})
        v = sector2_views.page(conn, grid, speed, "simple", cols, getattr(request.state, "user_id", None), page, key, back)
    return templates.TemplateResponse("_admin_tab_sectors2.html", {"request": request, "v": v, "d": v.get("d")})


@router.get("/admin/tab/sectors_us", response_class=HTMLResponse)
def tab_sectors_us(request: Request, speed: str = "fut"):
    """The old address of the US tab: the US side of Sector rotation."""
    return tab_sectors2(request, mkt="us", page="today", key="", back="today", grid="industry", speed=speed, cols="price")


@router.get("/admin/sectors_us/{key}", response_class=HTMLResponse)
def sector_us_detail(request: Request, key: str):
    from app.futures import us_sector
    with store.connect() as conn:
        d = us_sector.detail(conn, key)
    if not d:
        raise HTTPException(status_code=404, detail="No such sector")
    return templates.TemplateResponse("_sector_us_detail.html", {"request": request, "d": d})


@router.get("/admin/sectors2/{key}", response_class=HTMLResponse)
def sector2_detail(request: Request, key: str):
    with store.connect() as conn:
        d = sector2_views.detail(conn, key)
    if not d:
        raise HTTPException(status_code=404, detail="No such sector")
    return templates.TemplateResponse("_sector2_detail.html", {"request": request, "d": d})


@router.get("/admin/tab/backtests", response_class=HTMLResponse)
def tab_backtests(request: Request):
    """The back-test reference cards: fixed figures in the template, no database read."""
    return templates.TemplateResponse("_admin_tab_backtests.html", {"request": request})


# ------------------------------------------------------------------------------------------------------------------------ the pull
def _runs(m, n: int = 1):
    return m.execute("SELECT * FROM ingestion_runs WHERE source_name = ? ORDER BY id DESC LIMIT ?", (SOURCE, n)).fetchall()


@router.post("/admin/futures/pull")
def pull_now(sessions: int | None = Form(None)):
    """Start the pull on the app's job pool (the same path as the scheduled job). One at a time."""
    from app.ingestion.runner import enqueue_ingestion

    with get_market_conn() as m:
        last = _runs(m)
        if last and last[0]["status"] in ("queued", "running"):
            return JSONResponse({"error": "A pull is already running."}, status_code=409)
    run_id = enqueue_ingestion(SOURCE, "prices", limit=sessions if sessions and 5 <= sessions <= 400 else None)
    return {"ok": True, "run_id": run_id}


@router.get("/admin/futures/pull/status")
def pull_status():
    with get_market_conn() as m:
        rows = _runs(m)
    with store.connect() as conn:
        last = derive.last_session(conn)
    if not rows:
        return {"state": "never", "last_session": last}
    r = rows[0]
    return {"state": r["status"], "rows": r["rows_written"], "started": r["started_at"], "finished": r["finished_at"], "error": r["error_message"], "last_session": last}


# ------------------------------------------------------------------------------------------------------------------------ tracking
@router.get("/admin/futures/search/stocks")
def search(q: str = Query("", max_length=30)):
    """F&O stocks whose symbol or name matches, for the Add stock box."""
    needle = q.strip().upper()
    with store.connect() as conn:
        syms = derive.fno_symbols(conn)
        have = {r["symbol"] for r in conn.execute("SELECT symbol FROM tracked")}
    names = derive.market_names(syms)
    out = []
    for s in syms:
        nm = names.get(s, {}).get("name") or ""
        if needle and needle not in s and needle not in nm.upper():
            continue
        out.append(dict(symbol=s, name=derive.pretty_name(nm, s), tracked=s in have, rank=(0 if s == needle else 1 if s.startswith(needle) else 2)))
    out.sort(key=lambda r: (r["rank"], r["symbol"]))
    return out[:12]


def _refresh_in_background(symbol: str) -> None:
    """Filings, actions and deals for a newly tracked stock (a few NSE requests): off the request, since NSE can be slow."""
    def work():
        try:
            from app.futures import nse
            with store.connect() as conn:
                pull.refresh_symbol(conn, nse.Client(store.raw_dir()), symbol)
        except Exception:  # noqa: BLE001 - the next pull retries
            pass
    threading.Thread(target=work, daemon=True, name=f"futures-refresh-{symbol}").start()


def _ensure_tracked(conn, symbol: str, bucket: str = "watching") -> bool:
    """Track a stock if it is not already. Returns True when it was added. Only F&O stocks can be tracked."""
    if conn.execute("SELECT 1 FROM tracked WHERE symbol = ?", (symbol,)).fetchone():
        return False
    if symbol not in derive.fno_symbols(conn):
        raise HTTPException(400, f"{symbol} is not an F&O stock in the stored data.")
    nm = derive.market_names([symbol]).get(symbol, {})
    idx = derive.guess_sector_index(nm.get("name"), nm.get("sector"), set(derive.index_names(conn)))
    conn.execute("INSERT INTO tracked (symbol, bucket, name, sector_index, added_at) VALUES (?,?,?,?,?)",
                 (symbol, bucket if bucket in ("open", "planned", "watching") else "watching", derive.pretty_name(nm.get("name"), symbol), idx,
                  datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return True


@router.post("/admin/futures/track")
def track(symbol: str = Form(...), bucket: str = Form("watching"), back: str = Form("list")):
    symbol = _symbol(symbol.strip())
    with store.connect() as conn:
        added = _ensure_tracked(conn, symbol, bucket)
        conn.commit()
    if added:
        _refresh_in_background(symbol)
    return RedirectResponse(f"/admin/futures/{symbol}" if back == "stock" else "/admin?tab=futures", status_code=303)


@router.post("/admin/futures/{symbol}/untrack")
def untrack(symbol: str):
    symbol = _symbol(symbol)
    with store.connect() as conn:
        conn.execute("DELETE FROM tracked WHERE symbol = ?", (symbol,))
        conn.commit()
    return RedirectResponse("/admin?tab=futures", status_code=303)


@router.post("/admin/futures/{symbol}/bucket")
def set_bucket(symbol: str, bucket: str = Form(...)):
    symbol = _symbol(symbol)
    if bucket not in ("open", "planned", "watching"):
        raise HTTPException(400, "Unknown group")
    with store.connect() as conn:
        _ensure_tracked(conn, symbol, bucket)
        conn.execute("UPDATE tracked SET bucket = ? WHERE symbol = ?", (bucket, symbol))
        conn.commit()
    return _back(symbol)


@router.post("/admin/futures/{symbol}/sector-index")
def set_sector_index(symbol: str, index: str = Form("")):
    symbol = _symbol(symbol)
    with store.connect() as conn:
        _ensure_tracked(conn, symbol)
        ok = index in set(derive.index_names(conn))
        conn.execute("UPDATE tracked SET sector_index = ? WHERE symbol = ?", (index if ok else None, symbol))
        conn.commit()
    return _back(symbol, "data")


@router.post("/admin/futures/{symbol}/note")
def set_note(symbol: str, note: str = Form("")):
    symbol = _symbol(symbol)
    with store.connect() as conn:
        _ensure_tracked(conn, symbol)
        conn.execute("UPDATE tracked SET note = ? WHERE symbol = ?", (note.strip()[:2000] or None, symbol))
        conn.commit()
    return _back(symbol, "plan", "#notes")


# ------------------------------------------------------------------------------------------------------------------------ plan, fills, settings
@router.post("/admin/futures/{symbol}/plan")
async def save_plan(request: Request, symbol: str):
    symbol = _symbol(symbol)
    form = {k: str(v) for k, v in (await request.form()).items()}
    with store.connect() as conn:
        added = _ensure_tracked(conn, symbol, "planned")
        planmod.save_plan(conn, symbol, form)
        # a stock with a live plan belongs in Planned, unless it is already held
        if conn.execute("SELECT bucket FROM tracked WHERE symbol = ?", (symbol,)).fetchone()["bucket"] == "watching" and form.get("status") in ("waiting", "check", "blocked", "hold"):
            conn.execute("UPDATE tracked SET bucket = 'planned' WHERE symbol = ?", (symbol,))
        conn.commit()
    if added:
        _refresh_in_background(symbol)
    return _back(symbol)


@router.post("/admin/futures/{symbol}/fill")
def add_fill(symbol: str, date: str = Form(...), kind: str = Form(...), lots: str = Form(""), price: str = Form(""), contract: str = Form(""), note: str = Form("")):
    symbol = _symbol(symbol)
    if not DAY.match(date) or kind not in ("buy", "sell", "note"):
        raise HTTPException(400, "Enter a date and a kind: buy, sell or note.")
    try:
        n = int(lots) if lots.strip() else None
        px = float(price.replace(",", "")) if price.strip() else None
    except ValueError:
        raise HTTPException(400, "Lots must be a whole number and the price a number.")
    if kind in ("buy", "sell") and (not n or n < 1 or not px or px <= 0):
        raise HTTPException(400, "A buy or sell needs lots and a price.")
    with store.connect() as conn:
        _ensure_tracked(conn, symbol, "planned")
        conn.execute("INSERT INTO fill (symbol, date, kind, lots, price, contract, note, created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (symbol, date, kind, n, px, contract.strip()[:20] or None, note.strip()[:300] or None, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        _sync_bucket(conn, symbol)
        conn.commit()
    return _back(symbol, "plan", "#log")


@router.post("/admin/futures/fill/{fill_id}/delete")
def delete_fill(fill_id: int):
    with store.connect() as conn:
        row = conn.execute("SELECT symbol FROM fill WHERE id = ?", (fill_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such entry")
        conn.execute("DELETE FROM fill WHERE id = ?", (fill_id,))
        _sync_bucket(conn, row["symbol"])
        conn.commit()
    return _back(row["symbol"], "plan", "#log")


def _sync_bucket(conn, symbol: str) -> None:
    """A stock with open lots is Open; when the lots go back to zero it returns to Planned."""
    fills = [dict(r) for r in conn.execute("SELECT * FROM fill WHERE symbol = ?", (symbol,))]
    pos = views.position(fills, 1, 0)
    cur = conn.execute("SELECT bucket FROM tracked WHERE symbol = ?", (symbol,)).fetchone()
    if not cur:
        return
    if pos and cur["bucket"] != "open":
        conn.execute("UPDATE tracked SET bucket = 'open' WHERE symbol = ?", (symbol,))
    elif not pos and cur["bucket"] == "open":
        conn.execute("UPDATE tracked SET bucket = 'planned' WHERE symbol = ?", (symbol,))


@router.post("/admin/futures/settings")
def save_settings(budget: str = Form(""), max_loss: str = Form("")):
    def money(v: str):
        v = v.replace(",", "").replace("₹", "").strip()
        try:
            return str(int(float(v))) if v and float(v) > 0 else None
        except ValueError:
            raise HTTPException(400, "Enter the amount in rupees, for example 500000.")
    with store.connect() as conn:
        store.set_setting(conn, "budget", money(budget))
        store.set_setting(conn, "max_loss", money(max_loss))
        conn.commit()
    return RedirectResponse("/admin?tab=futures", status_code=303)


# ------------------------------------------------------------------------------------------------------------------------ the trade agents
def _agents():
    """The existing admin proxy to the TradingAgents service (app/routes/agents.py); imported late so this page works without it."""
    from app.routes import agents as ag
    return ag


def _ticker(symbol: str) -> str:
    return f"{symbol}.NS"


class RunReq(BaseModel):
    analysts: list[str] = Field(min_length=1, max_length=4)
    depth: int = Field(default=1, ge=1, le=5)
    provider: str = Field(max_length=32)
    quick_model: str = Field(min_length=1, max_length=96)
    deep_model: str = Field(min_length=1, max_length=96)
    language: str = Field(default="English", max_length=32)


@router.post("/admin/futures/{symbol}/run")
def run_agents(symbol: str, body: RunReq):
    """Start the TradingAgents service on this stock, dated its latest stored session, and remember the run so the list can show its rating."""
    symbol = _symbol(symbol)
    with store.connect() as conn:
        last = derive.last_session(conn)
        if not last or symbol not in derive.fno_symbols(conn):
            raise HTTPException(400, "That stock has no stored data yet.")
    ag = _agents()
    try:
        res = ag._call("POST", "/api/runs", json=dict(ticker=_ticker(symbol), date=last, analysts=body.analysts, depth=body.depth, provider=body.provider,
                                                      quick_model=body.quick_model, deep_model=body.deep_model, language=body.language, portfolio=None))
    except HTTPException as e:
        return JSONResponse({"error": e.detail}, status_code=e.status_code)
    with store.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO agent_run (run_id, symbol, trade_date, started_at, source, status) VALUES (?,?,?,?, 'service', 'running')",
                     (res["id"], symbol, last, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        conn.commit()
    return {"ok": True, "run_id": res["id"], "date": last}


@router.get("/admin/futures/{symbol}/runs")
def agent_runs(symbol: str):
    """This stock's runs: the service's list (status and rating, refreshed into our own table) or, when the service is down, what we last saw."""
    symbol = _symbol(symbol)
    err = None
    try:
        for r in _agents()._call("GET", "/api/runs"):
            if (r.get("ticker") or "").upper() != _ticker(symbol):
                continue
            with store.connect() as conn:
                conn.execute("INSERT INTO agent_run (run_id, symbol, trade_date, started_at, source, status, rating) VALUES (?,?,?,?, 'service', ?, ?) "
                             "ON CONFLICT(run_id) DO UPDATE SET status = excluded.status, rating = COALESCE(excluded.rating, agent_run.rating)",
                             (r["id"], symbol, r.get("date"), r.get("created") or "", r.get("status"), r.get("rating")))
                conn.commit()
    except HTTPException as e:
        err = e.detail
    with store.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM agent_run WHERE symbol = ? ORDER BY started_at DESC LIMIT 8", (symbol,))]
    return {"runs": rows, "service_error": err}


# ------------------------------------------------------------------------------------------------------------------------ the stock and day pages
# Registered last: their patterns (/admin/futures/{symbol}, /admin/futures/{symbol}/{day}) would otherwise swallow the fixed paths above.
@router.get("/admin/futures/{symbol}", response_class=HTMLResponse)
def stock(request: Request, symbol: str, tab: str = "data", rows: str = "10"):
    symbol = _symbol(symbol)
    with store.connect() as conn:
        page = views.stock_page(conn, symbol, "plan" if tab == "plan" else "data", "all" if rows == "all" else int(rows) if rows in ("10", "20", "30") else 10)
    if page is None:
        return templates.TemplateResponse("futures_missing.html", {"request": request, "active_nav": "admin", "symbol": symbol}, status_code=404)
    return templates.TemplateResponse("futures_stock.html", {"request": request, "active_nav": "admin", "p": page})


@router.get("/admin/futures/{symbol}/{day}", response_class=HTMLResponse)
def day_page(request: Request, symbol: str, day: str):
    symbol = _symbol(symbol)
    if not DAY.match(day):
        raise HTTPException(404, "No such day")
    with store.connect() as conn:
        tr = conn.execute("SELECT sector_index FROM tracked WHERE symbol = ?", (symbol,)).fetchone()
        sector = tr["sector_index"] if tr else None
        if not sector:
            nm = derive.market_names([symbol]).get(symbol, {})
            sector = derive.guess_sector_index(nm.get("name"), nm.get("sector"), set(derive.index_names(conn)))
        v = derive.day_view(conn, symbol, day, sector)
        meta = dict(name=None)
        if v:
            nm = derive.market_names([symbol]).get(symbol, {})
            t = conn.execute("SELECT name FROM tracked WHERE symbol = ?", (symbol,)).fetchone()
            meta["name"] = (t["name"] if t and t["name"] else derive.pretty_name(nm.get("name"), symbol))
    if v is None:
        return templates.TemplateResponse("futures_missing.html", {"request": request, "active_nav": "admin", "symbol": symbol, "day": day}, status_code=404)
    return templates.TemplateResponse("futures_day.html", {"request": request, "active_nav": "admin", "v": v, "name": meta["name"]})
