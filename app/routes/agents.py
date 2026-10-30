"""Platform admin -> "Trading agents": run the TradingAgents multi-agent analysis from the admin and read its reports.

TradingAgents is NOT part of this app: it is its own service (its own venv, ~150 MB idle and 300-450 MB while a run is going), so it
cannot share this container's 640 MB. This module is a thin admin-only proxy to it (TRADINGAGENTS_URL, TRADINGAGENTS_TOKEN) and the
read-only data endpoint that service calls back to for Tenetfolio's fundamentals (AGENTS_DATA_TOKEN). Everything under /admin/ is already
gated to platform admins by AuthMiddleware; the one /internal path is public to the session check and guards itself with a token."""
import hmac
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


@router.post("/admin/agents/runs")
def agents_start(body: RunBody):
    return _call("POST", "/api/runs", json=body.model_dump())


def _ticker_for(symbol: str) -> str:
    """Tenetfolio's NSE:RELIANCE -> TradingAgents' RELIANCE.NS; NASDAQ:AAPL -> AAPL."""
    ex, _, code = symbol.partition(":")
    return f"{code}.NS" if ex == "NSE" else code


@router.get("/admin/agents/stocks")
def agents_stocks(q: str = Query("", max_length=40)):
    """Ticker suggestions from the stocks Tenetfolio holds, written the way TradingAgents wants them."""
    q = q.strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    with get_market_conn() as m:
        rows = m.execute(
            "SELECT symbol, name, market FROM stocks WHERE symbol LIKE ? OR name LIKE ? "
            "ORDER BY (symbol LIKE ?) DESC, (EXISTS (SELECT 1 FROM quarterly_data q WHERE q.symbol = stocks.symbol)) DESC, symbol LIMIT 8",
            (like, like, f"%:{q.upper()}%")).fetchall()
    return [{"ticker": _ticker_for(r["symbol"]), "name": r["name"], "market": r["market"]} for r in rows]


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
                         as_of: Optional[str] = Query(None, max_length=10), freq: str = Query("quarterly", max_length=10)):
    """Tenetfolio fundamentals for the TradingAgents vendor. Off (404) unless AGENTS_DATA_TOKEN is set; the caller sends it as a bearer token."""
    expected = os.environ.get("AGENTS_DATA_TOKEN", "")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not expected:
        raise HTTPException(404, "Not found")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return JSONResponse({"error": "Unauthorized."}, status_code=401)
    with get_market_conn() as m:
        return agents_data.render(m, kind, ticker, as_of, freq)
