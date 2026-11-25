"""Platform admin -> "Trading agents": run the TradingAgents multi-agent analysis from the admin and read its reports.

TradingAgents is NOT part of this app: it is its own service (its own venv, ~150 MB idle and 300-450 MB while a run is going), so it
cannot share this container's 640 MB. This module is a thin admin-only proxy to it (TRADINGAGENTS_URL, TRADINGAGENTS_TOKEN) and the
read-only data endpoint that service calls back to for Tenetfolio's fundamentals (AGENTS_DATA_TOKEN). Everything under /admin/ is already
gated to platform admins by AuthMiddleware; the one /internal path is public to the session check and guards itself with a token."""
import hmac
import json
import os
import re
from typing import Optional

import requests
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app import agents_data
from app.db import get_market_conn, get_users_conn
from app.templates_config import templates

router = APIRouter()

RUN_ID = re.compile(r"^[0-9a-f]{6,32}$")
TIMEOUT = 15


def _service() -> tuple[str, dict]:
    url = os.environ.get("TRADINGAGENTS_URL", "").rstrip("/")
    token = os.environ.get("TRADINGAGENTS_TOKEN", "")
    return url, ({"X-Agents-Token": token} if token else {})


def _call(method: str, path: str, **kw):
    """Forward to the TradingAgents service; every failure becomes a short message the page can show, never a stack trace."""
    url, headers = _service()
    if not url:
        raise HTTPException(503, "TradingAgents is not connected. Set TRADINGAGENTS_URL (and TRADINGAGENTS_TOKEN) for this app.")
    try:
        r = requests.request(method, url + path, headers=headers, timeout=TIMEOUT, **kw)
    except requests.RequestException:
        raise HTTPException(503, "Cannot reach the TradingAgents service. Is it running?")
    if r.status_code == 401:
        raise HTTPException(502, "The TradingAgents service rejected the token. Check TRADINGAGENTS_TOKEN.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail") or r.text[:200]
        except ValueError:
            detail = r.text[:200]
        raise HTTPException(r.status_code if r.status_code in (400, 404, 409) else 502, str(detail))
    return r.json()


@router.get("/admin/tab/agents", response_class=HTMLResponse)
def admin_tab_agents(request: Request):
    url, _ = _service()
    return templates.TemplateResponse("_admin_tab_agents.html", {"request": request, "connected": bool(url), "data_endpoint": bool(os.environ.get("AGENTS_DATA_TOKEN"))})


@router.get("/admin/agents/options")
def agents_options():
    return _call("GET", "/api/options")


@router.get("/admin/agents/runs")
def agents_runs():
    return _call("GET", "/api/runs")


@router.get("/admin/agents/runs/{run_id}")
def agents_run(run_id: str):
    if not RUN_ID.match(run_id):
        raise HTTPException(404, "No such run")
    return _call("GET", f"/api/runs/{run_id}")


class RunBody(BaseModel):
    ticker: str = Field(min_length=1, max_length=24)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    analysts: list[str] = Field(min_length=1, max_length=4)
    depth: int = Field(ge=1, le=5)
    provider: str = Field(max_length=32)
    quick_model: str = Field(min_length=1, max_length=96)
    deep_model: str = Field(min_length=1, max_length=96)
    language: str = Field(default="English", max_length=32)
    portfolio: Optional[dict] = None
    tenetfolio_report_id: Optional[int] = Field(default=None, ge=1)   # a finished Deep research report: its verified numbers become the analysts' fundamentals


def _own_report(report_id: int, user_id: int, need_done: bool = True):
    with get_users_conn() as u:
        row = u.execute("SELECT * FROM research_reports WHERE id = ? AND position_id = ? AND user_id = ?", (report_id, research_mod().NO_POSITION, user_id)).fetchone()
    if not row or (need_done and (row["status"] != "success" or not row["report_json"])):
        return None
    return row


def research_mod():
    from app.ai import research
    return research


@router.post("/admin/agents/runs")
def agents_start(request: Request, body: RunBody):
    if body.tenetfolio_report_id and not _own_report(body.tenetfolio_report_id, request.state.user_id):
        raise HTTPException(400, "That Deep research report is not finished or is not yours.")
    return _call("POST", "/api/runs", json=body.model_dump())


# ---- Deep research from the admin: any stock we hold, no tracked position ------------------------------------------------------------------------
def _symbol_for(ticker: str) -> str | None:
    """RELIANCE.NS / NSE:RELIANCE / AAPL -> the symbol Tenetfolio stores, or None when it is not a stock we hold."""
    t = (ticker or "").strip().upper()
    if t.endswith(".NS"):
        cand = [f"NSE:{t[:-3]}"]
    elif ":" in t:
        cand = [t]
    elif "." in t:
        return None
    else:
        cand = [f"NASDAQ:{t}", f"NSE:{t}"]
    with get_market_conn() as m:
        for c in cand:
            if m.execute("SELECT 1 FROM stocks WHERE symbol = ?", (c,)).fetchone():
                return c
    return None


class ResearchBody(BaseModel):
    ticker: str = Field(min_length=1, max_length=24)


@router.post("/admin/agents/research")
def agents_research_start(request: Request, body: ResearchBody):
    from app.ai.providers import build_chain
    from app.ingestion.runner import enqueue_research

    research, uid = research_mod(), request.state.user_id
    symbol = _symbol_for(body.ticker)
    if not symbol:
        raise HTTPException(404, "Deep research needs a stock Tenetfolio holds. Pick one from the list.")
    if not build_chain(uid):
        raise HTTPException(400, "Add an AI key in AI settings first: the report is written by an AI model.")
    if research.admin_used_today(uid) >= research.ADMIN_PER_DAY:
        raise HTTPException(429, f"You have started today's {research.ADMIN_PER_DAY} admin reports. Try again tomorrow.")
    report_id, created = research.queue_admin_research(uid, symbol)
    if created:
        enqueue_research(report_id)
    return {"report_id": report_id, "started": created, "symbol": symbol}


@router.get("/admin/agents/research/{report_id}")
def agents_research_status(request: Request, report_id: int):
    row = _own_report(report_id, request.state.user_id, need_done=False)
    if not row:
        raise HTTPException(404, "No such report")
    out = {"id": row["id"], "status": row["status"], "error": row["error"], "symbol": row["symbol"], "model": row["model"],
           "created_at": row["created_at"], "finished_at": row["finished_at"]}
    if row["status"] == "success" and row["report_json"]:
        rep = json.loads(row["report_json"])
        rep.pop("dossier", None)    # large; the analysts and the cross-check read it server side
        rep.pop("visuals", None)
        out["report"] = rep
    return out


_LEVEL = re.compile(r"\b(entry|stop[- ]?loss|stop|target|take[- ]profit)\b[^0-9\n]{0,40}?(\d[\d,]*\.?\d*)", re.I)


@router.get("/admin/agents/crosscheck")
def agents_crosscheck(request: Request, report: int = Query(ge=1), run: str = Query(max_length=32)):
    """Check the trading view against the research it was given: do the Fundamentals analyst's numbers appear in the verified dossier, and are the trader's price
    levels near the real price."""
    from app.ai import textcheck

    if not RUN_ID.match(run):
        raise HTTPException(404, "No such run")
    row = _own_report(report, request.state.user_id)
    if not row:
        raise HTTPException(404, "No such report")
    payload = json.loads(row["report_json"])
    dossier = payload.get("dossier") or ""
    snap = _call("GET", f"/api/runs/{run}").get("snapshot") or {}
    fundamentals = snap.get("fundamentals_report") or ""
    unmatched, counted = textcheck.figures_not_in_sources(fundamentals, dossier) if fundamentals and dossier else ([], 0)
    meta = payload.get("meta") or {}
    last = meta.get("ref_price")
    levels = []
    for label, text in (("Trader plan", snap.get("trader_investment_plan") or ""), ("Final decision", snap.get("final_trade_decision") or "")):
        for kind, num in _LEVEL.findall(re.sub(r"target entry", "entry", text, flags=re.I)):
            try:
                v = float(num.replace(",", ""))
            except ValueError:
                continue
            if v <= 0:
                continue
            gap = round((v / last - 1) * 100, 1) if last else None
            flag = bool(last) and (abs(gap) > 15 or v < 0.2 * last or v > 5 * last)
            levels.append({"where": label, "kind": kind.lower().replace("-", " "), "value": v, "vs_last_pct": gap, "flag": flag})
    seen, uniq = set(), []
    for lv in levels:
        k = (lv["kind"], lv["value"])
        if k not in seen:
            seen.add(k)
            uniq.append(lv)
    return {"counted": counted, "not_in_dossier": [round(x, 2) for x in dict.fromkeys(unmatched)][:15],
            "in_dossier_pct": round(100 * (counted - len(unmatched)) / counted) if counted else None,
            "levels": uniq[:8], "last_price": last, "last_price_date": meta.get("ref_date"), "currency": meta.get("currency")}


def _ticker_for(symbol: str) -> str:
    """Tenetfolio's NSE:RELIANCE -> TradingAgents' RELIANCE.NS; NASDAQ:AAPL -> AAPL."""
    ex, _, code = symbol.partition(":")
    return f"{code}.NS" if ex == "NSE" else code


@router.get("/admin/agents/stocks")
def agents_stocks(request: Request, q: str = Query("", max_length=40)):
    """The ticker dropdown. Empty query: the admin's own holdings and watchlist, then the largest Indian companies. With a query: stocks Tenetfolio
    holds, exact symbol first, then symbol prefix, then name prefix, then anything containing it. Tickers are written the way TradingAgents wants them."""
    q = re.sub(r"[%_\\]", "", q.strip())
    def row(r, group):
        return {"ticker": _ticker_for(r["symbol"]), "name": r["name"], "market": r["market"], "group": group}
    if not q:
        out = []
        with get_users_conn() as u:
            mine = u.execute(
                "SELECT DISTINCT t.symbol, s.name, s.market, MAX(t.anchor_type = 'position') AS held FROM tracked_positions t "
                "JOIN market.stocks s ON s.symbol = t.symbol WHERE t.user_id = ? AND t.status = 'active' "
                "GROUP BY t.symbol ORDER BY held DESC, s.name LIMIT 12", (request.state.user_id,)).fetchall()
        out += [row(r, "Your holdings and watchlist") for r in mine]
        with get_market_conn() as m:
            top = m.execute(
                "SELECT s.symbol, s.name, s.market FROM stock_metrics k JOIN stocks s ON s.symbol = k.symbol "
                "WHERE k.market = 'IN' AND k.mcap IS NOT NULL ORDER BY k.mcap DESC LIMIT 12").fetchall()
        have = {r["ticker"] for r in out}
        out += [r for r in (row(t, "Largest Indian companies") for t in top) if r["ticker"] not in have][:10]
        return out
    up = q.upper()
    with get_market_conn() as m:
        rows = m.execute(
            "SELECT symbol, name, market, CASE WHEN UPPER(substr(symbol, instr(symbol, ':') + 1)) = ?1 THEN 0 "
            "WHEN UPPER(substr(symbol, instr(symbol, ':') + 1)) LIKE ?1 || '%' THEN 1 WHEN UPPER(name) LIKE ?1 || '%' THEN 2 ELSE 3 END AS rank "
            "FROM stocks WHERE UPPER(symbol) LIKE '%' || ?1 || '%' OR UPPER(name) LIKE '%' || ?1 || '%' "
            "ORDER BY rank, COALESCE((SELECT k.mcap FROM stock_metrics k WHERE k.symbol = stocks.symbol), -1) DESC, length(symbol), symbol LIMIT 10", (up,)).fetchall()
    return [row(r, "Tenetfolio stocks") for r in rows]


@router.get("/admin/agents/holdings")
def agents_holdings(request: Request):
    """The signed-in admin's own held positions, as TradingAgents' portfolio JSON."""
    with get_users_conn() as u:
        rows = u.execute(
            "SELECT symbol, quantity, buy_price FROM tracked_positions WHERE user_id = ? AND anchor_type = 'position' AND status = 'active' "
            "AND quantity IS NOT NULL", (request.state.user_id,)).fetchall()
    return {"positions": [{"ticker": _ticker_for(r["symbol"]), "quantity": r["quantity"], "average_price": r["buy_price"]} for r in rows]}


@router.get("/internal/agents/data")
def agents_data_endpoint(request: Request, kind: str = Query(max_length=16), ticker: str = Query(max_length=24),
                         as_of: Optional[str] = Query(None, max_length=10), freq: str = Query("quarterly", max_length=10),
                         report: Optional[int] = Query(None, ge=1)):
    """Tenetfolio fundamentals for the TradingAgents vendor. Off (404) unless AGENTS_DATA_TOKEN is set; the caller sends it as a bearer token."""
    expected = os.environ.get("AGENTS_DATA_TOKEN", "")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not expected:
        raise HTTPException(404, "Not found")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return JSONResponse({"error": "Unauthorized."}, status_code=401)
    with get_market_conn() as m:
        if kind == "fundamentals" and report:   # a finished admin Deep research report for this very stock: its verified dossier is the fundamentals
            symbol = agents_data.resolve_symbol(m, ticker)
            with get_users_conn() as u:
                row = u.execute("SELECT * FROM research_reports WHERE id = ? AND position_id = ? AND status = 'success'", (report, research_mod().NO_POSITION)).fetchone()
            dossier = json.loads(row["report_json"]).get("dossier") if row and row["symbol"] == symbol and row["report_json"] else None
            if dossier:
                text = (f"# Deep research dossier: {symbol}\nEvery figure below was computed by Tenetfolio's code from exchange filings and IndianAPI statements, and each source is numbered. "
                        f"Written {row['finished_at']}.\n\n{agents_data.dossier_for_analysts(dossier)}")
                return {"found": True, "text": text, "latest_period": None, "symbol": symbol}
        return agents_data.render(m, kind, ticker, as_of, freq)
