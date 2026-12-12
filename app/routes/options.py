"""Platform admin -> Options lab. Local only, registered beside the Futures tracker (app.futures.enabled()). Everything under /admin/ is gated to
platform admins by AuthMiddleware. Nothing here places an order: the page back-tests a rule, checks it against a saved live chain, and keeps a
list of trades the user says they took."""
import re

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

import os

from app.options import broker, data, engine, feed, live, sweep
from app.options.engine import Params
from app.templates_config import templates

router = APIRouter()
if os.environ.get("OPTIONS_FEED", "1") != "0":
    feed.start()        # every few minutes in market hours: India VIX and the chains of open trades, from NSE
SYMBOL = re.compile(r"^[A-Z0-9&_\-]{1,20}$")
FIELDS = {"entry_dte": int, "entry_last": int, "exit_dte": int, "short_delta": float, "wing_delta": float, "stop_pct": float, "target_pct": float, "vix_min": float,
          "vix_max": float, "ivr_min": float, "ivr_max": float, "prem_min": float, "slip_pct": float, "slip_pts": float}


def _params(q) -> Params:
    p = Params()
    sym = (q.get("symbol") or p.symbol).strip().upper()
    if not SYMBOL.match(sym):
        raise HTTPException(400, "No such underlying")
    p.symbol = sym
    p.strategy = q.get("strategy") or p.strategy
    p.expiry_kind = q.get("expiry_kind") or p.expiry_kind
    if sym not in data.INDICES and "entry_dte" not in q:
        p.entry_dte = 30
    for k, cast in FIELDS.items():
        v = q.get(k)
        if v not in (None, ""):
            try:
                setattr(p, k, cast(float(v)))
            except ValueError:
                pass
    for attr in engine.CHOICE.values():
        setattr(p, attr, (q.get(attr) or "").strip().lower())
    return p.clean()


def _today(p: Params, q) -> dict:
    """Today's conditions and the saved settings' record in past sessions like it. The match uses the ticked conditions; until the user has
    ticked any it uses VIX and IV rank, and drops to one of them when too few past sessions had both."""
    cs = live.conditions(p.symbol)
    chosen = bool(q.get("like_set"))
    tries = [[k for k in q.getlist("like") if k in engine.CONDS]] if chosen else \
        [["vix", "ivr"], ["vix"] if p.symbol in data.INDICES else ["ivr"]]
    out = None
    for used in tries:
        want = {c["key"]: c["band"] for c in cs if c["key"] in used and c["band"]}
        out = dict(conds=cs, used=used, want=want, res=sweep.like(p.symbol, p.expiry_kind, want) if cs else None, dropped=out is not None)
        if out["res"] is None or out["res"]["rows"]:
            break
    return out


def _positions(q) -> dict | None:
    """The account's open option positions, grouped by underlying and expiry: only when the page was asked to read 5paisa (it takes seconds)."""
    if not q.get("pos"):
        return None
    try:
        rows = broker.positions()
    except broker.BrokerError as e:
        return dict(error=str(e), groups=[])
    tracked = {(t["symbol"], t["expiry"]) for t in live.trades() if t.get("src") == "5paisa"}
    groups = {}
    for x in rows:
        groups.setdefault((x["symbol"], x["expiry"]), []).append(x)
    return dict(error=None, groups=[dict(symbol=k[0], expiry=k[1], legs=v, mtm=sum(x["mtm"] for x in v), tracked=k in tracked) for k, v in sorted(groups.items())])


def _view(q) -> str:
    """Which half of the tab: the live system (the default when the tab opens) or back-testing (any link that carries a rule)."""
    v = q.get("view")
    return v if v in ("live", "lab") else ("lab" if len(q) else "live")


def _page(request: Request, p: Params, run: bool, error: str | None = None, q=None, view: str | None = None):
    q = q if q is not None else request.query_params
    view = view or _view(q)
    names = data.symbols()
    known = p.symbol in names
    result = eq = chk = today = None
    sw = {"at": None, "overview": [], "top": [], "held": False, "min_n": sweep.MIN_N, "choices": {}, "kinds": {}, "across": []}
    watch, opened, positions, suggested = [], [], None, []
    if not known:
        error = f"{p.symbol} has no stored option chains."
    if view == "lab":
        if known and run:
            result = engine.backtest(p)
            if result["stats"]:
                eq = engine.equity_svg(result["taken"], result["lot"])
        if known:
            chk = live.check_entry(p)
            today = _today(p, q)
        best, held = sweep.top(p.symbol, p.strategy)
        sw = {"at": sweep.saved_at(p.symbol), "overview": sweep.overview(p.symbol), "top": best, "held": held, "min_n": sweep.MIN_N,
              "choices": sweep.choices(p.symbol, p.strategy, p.expiry_kind), "kinds": sweep.kinds(p.symbol, p.strategy), "across": sweep.across()}
    else:
        watch, opened, positions = live.watch(), live.check_trades(), _positions(q)
        have = {tuple(sorted(w["w"]["params"].items())) for w in watch}
        syms = [s for s in dict.fromkeys(list(data.INDICES) + ([p.symbol] if known else [])) if s in names]
        suggested = []
        for sg in sweep.suggest(syms):
            sp = _params(dict(x.split("=", 1) for x in sg["qs"].split("&")))
            suggested.append(dict(sg, stored=tuple(sorted(sp.as_dict().items())) in have))
    ctx = {"request": request, "p": p, "names": names, "strategies": engine.STRATEGIES, "result": result, "eq": eq, "chk": chk, "error": error, "sw": sw,
           "uses_short": engine.USES_SHORT, "uses_wing": engine.USES_WING, "today": today, "conds": engine.CONDS, "feed": feed.status(), "watch": watch,
           "positions": positions, "open": opened, "suggested": suggested, "is_index": p.symbol in data.INDICES, "kind": engine.STRATEGIES[p.strategy][1],
           "last": data.last_session(), "view": view, "qs": "&".join(f"{k}={v}" for k, v in p.as_dict().items())}
    return templates.TemplateResponse("_admin_tab_options.html", ctx)


@router.get("/admin/tab/options", response_class=HTMLResponse)
def tab(request: Request, run: int = 0):
    return _page(request, _params(request.query_params), bool(run))


@router.post("/admin/options/refresh", response_class=HTMLResponse)
async def refresh(request: Request):
    """Pull India VIX and the chains this rule and its underlying's open trades need from NSE, then show the page again."""
    form = await request.form()
    p = _params(form)
    if form.get("all"):
        got = feed.refresh_all()
    else:
        got = feed.refresh(p) if p.symbol in data.symbols() else dict(error=None)
    return _page(request, p, bool(form.get("ran")), got["error"], q=form)


@router.post("/admin/options/watch", response_class=HTMLResponse)
async def watch_add(request: Request):
    form = await request.form()
    p = _params(form)
    if p.symbol in data.symbols():
        live.watch_add(p, str(form.get("note") or "")[:200])
        if form.get("pull"):
            feed.refresh(p)
    return _page(request, p, False, q=form, view="live")


@router.post("/admin/options/unwatch", response_class=HTMLResponse)
async def watch_drop(request: Request, watch_id: str = Form(...)):
    form = await request.form()
    live.watch_drop(watch_id)
    return _page(request, _params(form), False, q=form)


@router.post("/admin/options/track", response_class=HTMLResponse)
async def track(request: Request, pos_symbol: str = Form(...), pos_expiry: str = Form(...)):
    """Track the 5paisa option positions of one underlying and expiry as an open trade, under the form's stop, target and time exit."""
    form = await request.form()
    p = _params(form)
    try:
        legs = [x for x in broker.positions() if x["symbol"] == pos_symbol and x["expiry"] == pos_expiry]
    except broker.BrokerError as e:
        return _page(request, p, False, f"5paisa did not answer: {e}", q=form)
    live.take_position(p, legs)
    return _page(request, p, False, q=form)


@router.post("/admin/options/eod", response_class=HTMLResponse)
async def eod(request: Request):
    form = await request.form()
    started = feed.eod_start()
    return _page(request, _params(form), False, None if started else "The end-of-day update is already running.", q=form)


@router.post("/admin/options/take", response_class=HTMLResponse)
async def take(request: Request, lots: int = Form(1)):
    """Record the entry the live check shows as taken, at the prices shown."""
    form = await request.form()
    p = _params(form)
    chk = live.check_entry(p)
    if not chk.get("legs"):
        return _page(request, p, False, "There is no live entry to record.", q=form)
    live.take(p, chk, lots)
    return _page(request, p, False, q=form, view="live")


@router.post("/admin/options/drop", response_class=HTMLResponse)
async def drop(request: Request, trade_id: str = Form(...)):
    form = await request.form()
    live.drop(trade_id)
    return _page(request, _params(form), False, q=form)
