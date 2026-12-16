import json
import logging
from datetime import timedelta, date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import journal as journal_mod
from app import framework as fw
from app import alerts as alerts_mod
from app import backtest
from app.ai import status as rule_status
from app.ai.insights_engine import VERDICT_STATUS, expire_stale_runs, live_scan, queue_run, DISCLAIMER as STORY_DISCLAIMER
from app.db import get_market_conn, get_users_conn
from app.ingestion.runner import enqueue_insights, enqueue_position_analysis, enqueue_research
from app.templates_config import templates
from app.tracking import already_tracked, create_tracked_position, nearest_price_on_or_before

logger = logging.getLogger(__name__)

router = APIRouter()


def _sparkline_points(prices, width=400, height=140, pad=20):
    if len(prices) < 2:
        return "", None, None
    values = [p["close"] for p in prices]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    n = len(values)
    step = (width - 2 * pad) / (n - 1)

    def y(v):
        return (height - pad) - ((v - lo) / span) * (height - 2 * pad)

    pts = " ".join(f"{pad + i * step:.1f},{y(v):.1f}" for i, v in enumerate(values))
    return pts, {"x": pad, "y": y(values[0]), "v": values[0]}, {"x": width - pad, "y": y(values[-1]), "v": values[-1]}


@router.get("/management", response_class=HTMLResponse)
def management_screen(request: Request, focus: int | None = None, imported: int | None = None, skipped: int | None = None, analyzing: int | None = None):
    user_id = request.state.user_id
    expire_stale_runs()  # a run left "running" by a crash must not keep this page polling for ever
    if focus:  # the old inline detail panel moved to the stock's own story page
        return RedirectResponse(f"/management/{focus}", status_code=303)
    with get_users_conn() as u:
        positions = u.execute(
            """
            SELECT tp.*, ps.since_anchor_pct, ps.one_yr_pct, ps.valuation_label, ps.signal,
                   ps.trigger_type, ps.checked_at, ps.reasoning_json, ps.analysis_json,
                   (SELECT MAX(s.checked_at) FROM position_snapshots s WHERE s.position_id = tp.id AND s.analysis_json IS NOT NULL) AS analysed_at,
                   (SELECT r.status FROM insight_runs r WHERE r.position_id = tp.id ORDER BY r.id DESC LIMIT 1) AS run_status,
                   (SELECT r.error FROM insight_runs r WHERE r.position_id = tp.id ORDER BY r.id DESC LIMIT 1) AS run_error
            FROM tracked_positions tp
            JOIN position_snapshots ps ON ps.position_id = tp.id
            -- Latest snapshot per position only: Insights writes a new row per stock per run, so an unfiltered join
            -- would return one row PER SNAPSHOT, not per position.
            AND ps.id = (SELECT MAX(ps2.id) FROM position_snapshots ps2 WHERE ps2.position_id = tp.id)
            WHERE tp.user_id = ? AND tp.status = 'active'
            ORDER BY tp.anchor_type, tp.symbol
            """,
            (user_id,),
        ).fetchall()
        settings = u.execute("SELECT auto_insights FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        closed = u.execute("SELECT * FROM tracked_positions WHERE user_id = ? AND status = 'exited' ORDER BY closed_at DESC", (user_id,)).fetchall()
        unread_alerts = alerts_mod.recent(u, user_id, 5, unread_only=True)
        unread_total = alerts_mod.unread_count(u, user_id)
        stored = rule_status.stored_many(u, user_id)
        missing = [r for r in positions if r["id"] not in stored]
        if missing:  # a stock added since the last nightly run: work its status out now (no AI), a handful per page view at most
            book = rule_status.book_weights(u, user_id)
            for r in missing[:12]:
                try:
                    rule_status.record(u, r["id"], user_id, rule_status.compute_for_position(u, r, book))
                except Exception:  # noqa: BLE001 - one stock with odd data must not break the page
                    logger.exception("status for %s could not be computed", r["symbol"])
            u.commit()
            stored = rule_status.stored_many(u, user_id)

    # Returns come from live prices, not the stored snapshot: a freshly imported/added stock only has the placeholder
    # snapshot (0.0% / 0%) until its first analysis runs, which made every new row read "+0.0%".
    live = {}
    with get_users_conn() as u2:
        for r in positions:
            rows = u2.execute("SELECT date, close FROM market.price_history WHERE symbol = ? ORDER BY date DESC LIMIT 1", (r["symbol"],)).fetchone()
            if not rows or not rows["close"]:
                continue
            last_d, last_c = rows["date"], rows["close"]
            base = r["buy_price"]
            if not base:  # watchlist: price on/after the day tracking started
                b = u2.execute("SELECT close FROM market.price_history WHERE symbol = ? AND date >= ? ORDER BY date LIMIT 1", (r["symbol"], r["anchor_date"])).fetchone()
                base = b["close"] if b else None
            yago = (date.fromisoformat(last_d) - timedelta(days=365)).isoformat()
            y = u2.execute("SELECT close FROM market.price_history WHERE symbol = ? AND date <= ? ORDER BY date DESC LIMIT 1", (r["symbol"], yago)).fetchone()
            live[r["id"]] = {
                "since_anchor_pct": round((last_c / base - 1) * 100, 1) if base else None,
                "one_yr_pct": round((last_c / y["close"] - 1) * 100, 0) if y and y["close"] else None,
            }

    enriched = []
    for r in positions:
        d = dict(r)
        d.update(live.get(r["id"], {}))
        d["rule_status"] = stored.get(r["id"])
        a = json.loads(d.pop("analysis_json")) if r["analysis_json"] else None
        flags = (a or {}).get("story_flags") or []
        d["bad_flags"] = sum(1 for f in flags if f["level"] in ("warning", "alert"))
        d["has_alert"] = any(f["level"] == "alert" for f in flags)
        enriched.append(d)
    positions = enriched

    counts = {
        "all": len(positions),
        "positions": sum(1 for p in positions if p["anchor_type"] == "position"),
        "watchlist": sum(1 for p in positions if p["anchor_type"] == "watchlist"),
    }
    return templates.TemplateResponse(
        "management.html",
        {
            "request": request,
            "active_nav": "management",
            "positions": positions,
            "unread_alerts": unread_alerts, "unread_total": unread_total,
            "closed": closed,
            "counts": counts,
            "imported": imported,
            "skipped": skipped,
            "analyzing": analyzing,
            "auto_insights": True if settings is None else bool(settings["auto_insights"]),
            "any_running": any(p["run_status"] in ("queued", "running") for p in positions),
        },
    )


def _entry(snap, older_analysis):
    """One timeline entry from a position_snapshots row; `older_analysis` is the previous analysed entry, for change flags."""
    a = json.loads(snap["analysis_json"]) if snap["analysis_json"] else None
    changed = []
    if a and older_analysis:
        if a["verdict"] != older_analysis["verdict"]:
            changed.append(f"Status {VERDICT_STATUS.get(older_analysis['verdict'], older_analysis['verdict'])} → {VERDICT_STATUS.get(a['verdict'], a['verdict'])}")
        if a["bucket"] != older_analysis["bucket"]:
            changed.append(f"Bucket {older_analysis['bucket']} → {a['bucket']}")
        if a["speed2"]["status"] != older_analysis["speed2"]["status"]:
            changed.append(f"Speed 2: {older_analysis['speed2']['status'].replace('_', ' ')} → {a['speed2']['status'].replace('_', ' ')}")
    return {
        "id": snap["id"], "at": snap["checked_at"], "analysis": a, "changed": changed,
        "signal": snap["signal"], "bucket": snap["valuation_label"],
        "legacy": [] if a else json.loads(snap["reasoning_json"] or "[]"),
        "trigger": snap["trigger_type"],
    }


@router.get("/management/{position_id:int}", response_class=HTMLResponse)
def management_story(request: Request, position_id: int, all: int = 0):
    """One tracked stock's running story: the latest framework verdict in full, then every earlier daily entry."""
    user_id = request.state.user_id
    with get_users_conn() as u:
        pos = u.execute("SELECT * FROM tracked_positions WHERE id = ? AND user_id = ? AND status IN ('active', 'exited')", (position_id, user_id)).fetchone()
        if not pos:
            return RedirectResponse("/management", status_code=303)
        stock = u.execute("SELECT name, sector, market FROM market.stocks WHERE symbol = ?", (pos["symbol"],)).fetchone()
        events = list(reversed(journal_mod.entries(u, position_id)))  # newest first for display
        limit = 400 if all else 30
        snaps = u.execute("SELECT * FROM position_snapshots WHERE position_id = ? ORDER BY id DESC LIMIT ?", (position_id, limit + 1)).fetchall()
        total = u.execute("SELECT COUNT(*) FROM position_snapshots WHERE position_id = ? AND analysis_json IS NOT NULL", (position_id,)).fetchone()[0]
        run = u.execute("SELECT * FROM insight_runs WHERE position_id = ? ORDER BY id DESC LIMIT 1", (position_id,)).fetchone()
        scan = live_scan(u, user_id, pos["symbol"])           # recomputed now, from the user's current rules
        rule_layers = fw.layers(u, user_id, pos["symbol"])
        story_over = fw.story_stock_override(u, user_id, pos["symbol"])
        rule_sets = fw.list_sets(u, user_id)
        _sc = int(fw.story_layers(u, user_id)["story_scope"]["value"])
        story_eff = (fw.story_days(story_over) if story_over else 0) if story_over is not None else (fw.DEFAULT_STORY_DAYS if (_sc == 2 or (_sc == 1 and pos["anchor_type"] == "position")) else 0)
        assigned_set_id = fw.assigned_set(u, user_id, pos["symbol"])
        sizing = fw.sizing_plan(u, user_id)
        story_scope = fw.story_layers(u, user_id)["story_scope"]
        rule_state = status_hist = None
        if pos["status"] == "active":  # the status against the user's CURRENT rules, no AI: it is there before any story has run
            try:
                rule_state = rule_status.compute_for_position(u, pos)
                rule_status.record(u, position_id, user_id, rule_state)
                u.commit()
                status_hist = rule_status.history(u, position_id, 8)
            except Exception:  # noqa: BLE001 - the story page must still open
                logger.exception("status for %s could not be computed", pos["symbol"])
    more = len(snaps) > limit
    snaps = snaps[:limit]
    entries, analysed = [], []
    for s in snaps:
        older = next((e["analysis"] for e in analysed_after(snaps, s)), None)
        entries.append(_entry(s, older))
    analysed = [e for e in entries if e["analysis"]]
    latest = analysed[0] if analysed else None
    with get_market_conn() as m:
        px = m.execute("SELECT date, close FROM price_history WHERE symbol = ? ORDER BY date DESC LIMIT 1", (pos["symbol"],)).fetchone()
    price = px["close"] if px else None
    cur = "₹" if (stock and stock["market"] == "IN") else "$"
    qty, avg = pos["quantity"], pos["buy_price"]
    live = {
        "cur": cur, "price": price, "price_date": px["date"] if px else None, "qty": qty, "avg": avg,
        "value": qty * price if qty and price else None,
        "ret_pct": (price / avg - 1) * 100 if price and avg else None,
        "exit_ret_pct": (pos["exit_price"] / avg - 1) * 100 if pos["exit_price"] and avg else None,
    }
    default_price = round(price, 2) if price else None
    from app.ai.insights_engine import position_weight
    with get_users_conn() as _u:
        weight = position_weight(_u, pos, price) if pos["status"] == "active" else None
    size = {"weight": weight, "max": sizing["size_max"], "target": sizing["size_target"], "watch": sizing["size_watch"], "exit_days": sizing["exit_days"]}
    return templates.TemplateResponse(
        "management_story.html",
        {
            "request": request, "active_nav": "management", "pos": pos, "stock": stock, "events": events, "live": live,
            "today": journal_mod.today_ist().isoformat(), "default_price": default_price, "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
            "latest": latest, "history": [e for e in entries if e is not latest and (e["analysis"] or (e["legacy"] and not e["legacy"][0].startswith("Just added")))],
            "scan": scan, "rule_layers": rule_layers, "rule_state": rule_state, "status_hist": status_hist,
            "size": size, "story_over": story_over, "story_eff": story_eff, "rule_sets": rule_sets, "assigned_set_id": assigned_set_id, "story_default": dict(fw.STORY_BY_KEY["story_scope"]["choices"]).get(int(story_scope["value"]), ""),
            "run": run, "running": bool(run and run["status"] in ("queued", "running")),
            "total_entries": total, "more": more, "story_disclaimer": STORY_DISCLAIMER,   # always the current wording, not the one saved inside an older story
        },
    )


@router.get("/management/{position_id:int}/timeline", response_class=HTMLResponse)
def management_timeline(request: Request, position_id: int):
    """The 'Rules over time' tab: the user's current rules replayed at each past result date (app/backtest.py). Loaded on demand."""
    user_id = request.state.user_id
    with get_users_conn() as u:
        pos = u.execute("SELECT * FROM tracked_positions WHERE id = ? AND user_id = ? AND status IN ('active', 'exited')", (position_id, user_id)).fetchone()
        if not pos:
            return HTMLResponse("<p>That stock is not in your list.</p>", status_code=404)
        try:
            tl = backtest.timeline_for_position(u, pos)
        except Exception:  # noqa: BLE001 - say so plainly rather than break the tab
            logger.exception("rules over time failed for %s", pos["symbol"])
            return HTMLResponse('<div class="card"><div class="empty"><h3>Could not replay this stock</h3><p>Try again in a moment.</p></div></div>', status_code=500)
    return templates.TemplateResponse("_rules_timeline.html", {"request": request, "tl": tl, "chart": backtest.chart_svg(tl)})


def analysed_after(snaps, current):
    """Snapshots older than `current` (snaps is newest-first) that carry a full analysis, nearest first."""
    seen = False
    for s in snaps:
        if s["id"] == current["id"]:
            seen = True
            continue
        if seen and s["analysis_json"]:
            yield {"analysis": json.loads(s["analysis_json"])}


MANUAL_PER_DAY = 30
MANUAL_COOLDOWN_MIN = 2


@router.post("/management/{position_id:int}/analyze")
def management_analyze(request: Request, position_id: int):
    """Run the framework analysis for ONE tracked stock now. Returns immediately; the page polls /status."""
    user_id = request.state.user_id
    with get_users_conn() as u:
        if not u.execute("SELECT 1 FROM tracked_positions WHERE id = ? AND user_id = ? AND status = 'active'", (position_id, user_id)).fetchone():
            return JSONResponse({"error": "That stock isn't in your tracked list."}, status_code=404)
        recent = u.execute(
            "SELECT 1 FROM insight_runs WHERE position_id = ? AND status = 'success' AND finished_at > datetime('now', ?)",
            (position_id, f"-{MANUAL_COOLDOWN_MIN} minutes")).fetchone()
        today = u.execute("SELECT COUNT(*) FROM insight_runs WHERE user_id = ? AND trigger = 'manual' AND started_at > datetime('now', '-1 day')", (user_id,)).fetchone()[0]
    if recent:
        return JSONResponse({"error": "This stock was analysed a moment ago — give it a couple of minutes."}, status_code=429)
    if today >= MANUAL_PER_DAY and not request.state.is_admin:
        return JSONResponse({"error": f"You've used today's {MANUAL_PER_DAY} manual analyses. The daily job still runs automatically."}, status_code=429)
    from app.ai import limits
    if limits.on_platform_key(user_id):
        block = limits.story_block_reason(user_id)
        if block:
            limits.record("story", {"platform": True}, None, user_id, status="blocked")
            return JSONResponse({"error": block, "need_key": True, "upgrade": not limits.is_pro(user_id)}, status_code=402)
    run_id, created = queue_run(user_id, position_id, "manual")
    if created:
        enqueue_position_analysis(run_id)
    return {"run_id": run_id, "started": created}


@router.get("/management/{position_id:int}/status")
def management_status(request: Request, position_id: int):
    user_id = request.state.user_id
    with get_users_conn() as u:
        run = u.execute("SELECT r.id, r.status, r.error FROM insight_runs r JOIN tracked_positions tp ON tp.id = r.position_id "
                        "WHERE r.position_id = ? AND tp.user_id = ? ORDER BY r.id DESC LIMIT 1", (position_id, user_id)).fetchone()
    return {"run": dict(run) if run else None}


# ---- Deep research (app/ai/research.py): a long sourced report, started by hand --------------------------------------------------------------
def _owned_position(u, user_id, position_id):
    return u.execute("SELECT * FROM tracked_positions WHERE id = ? AND user_id = ? AND status IN ('active','exited')", (position_id, user_id)).fetchone()


@router.post("/management/{position_id:int}/research")
async def research_start(request: Request, position_id: int):
    from app.ai import research
    from app.ai.providers import build_chain

    user_id = request.state.user_id
    with get_users_conn() as u:
        if not u.execute("SELECT 1 FROM tracked_positions WHERE id = ? AND user_id = ? AND status = 'active'", (position_id, user_id)).fetchone():
            return JSONResponse({"error": "That stock isn't in your tracked list."}, status_code=404)
    if not build_chain(user_id):
        return JSONResponse({"error": "Add an AI key in AI settings first: the report is written by an AI model."}, status_code=400)
    from app.ai import limits
    if limits.on_platform_key(user_id):
        block = limits.research_block_reason(user_id)
        if block:
            if "still being written" not in block:
                limits.record("research", {"platform": True}, None, user_id, status="blocked")
            return JSONResponse({"error": block, "need_key": True, "upgrade": not limits.is_pro(user_id)}, status_code=402 if "still being written" not in block else 429)
    if research.used_today(user_id) >= research.MANUAL_PER_DAY and not request.state.is_admin:
        return JSONResponse({"error": f"You've started today's {research.MANUAL_PER_DAY} reports. Try again tomorrow."}, status_code=429)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - older pages post no body
        body = {}
    rule_set = body.get("rule_set") if isinstance(body, dict) else None
    report_id, created = research.queue_research(user_id, position_id, int(rule_set) if str(rule_set or "").isdigit() else None)
    if created:
        enqueue_research(report_id)
    return {"report_id": report_id, "started": created}


@router.get("/management/{position_id:int}/research/status")
def research_status(request: Request, position_id: int):
    with get_users_conn() as u:
        r = u.execute("SELECT id, status, error FROM research_reports WHERE position_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (position_id, request.state.user_id)).fetchone()
    return {"report": dict(r) if r else None}


@router.get("/management/{position_id:int}/research", response_class=HTMLResponse)
@router.get("/management/{position_id:int}/research/{report_id:int}", response_class=HTMLResponse)
def research_page(request: Request, position_id: int, report_id: int | None = None):
    from app.ai import research

    user_id = request.state.user_id
    with get_users_conn() as u:
        pos = _owned_position(u, user_id, position_id)
        if not pos:
            return RedirectResponse("/management", status_code=303)
        if report_id:
            row = u.execute("SELECT * FROM research_reports WHERE id = ? AND position_id = ? AND user_id = ?", (report_id, position_id, user_id)).fetchone()
        else:  # the newest report that is finished, else whatever is newest (running or failed)
            row = (u.execute("SELECT * FROM research_reports WHERE position_id = ? AND user_id = ? AND status = 'success' ORDER BY id DESC LIMIT 1", (position_id, user_id)).fetchone()
                   or u.execute("SELECT * FROM research_reports WHERE position_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (position_id, user_id)).fetchone())
        busy = u.execute("SELECT id, status FROM research_reports WHERE position_id = ? AND user_id = ? AND status IN ('queued','running') ORDER BY id DESC LIMIT 1", (position_id, user_id)).fetchone()
        history = u.execute("SELECT id, status, created_at, model FROM research_reports WHERE position_id = ? AND user_id = ? ORDER BY id DESC LIMIT 12", (position_id, user_id)).fetchall()
        from app import framework as fw_sets
        rule_sets = fw_sets.list_sets(u, user_id)
        a_id = fw_sets.assigned_set(u, user_id, pos["symbol"])
    report = json.loads(row["report_json"]) if row and row["report_json"] else None
    return templates.TemplateResponse("research_report.html", {
        "request": request, "active_nav": "management", "pos": pos, "row": row, "report": report, "busy": busy, "history": history,
        "left_today": max(0, research.MANUAL_PER_DAY - research.used_today(user_id)), "per_day": research.MANUAL_PER_DAY, "no_limit": request.state.is_admin,
        "rule_sets": rule_sets, "assigned_set_id": a_id})


@router.post("/management/{position_id:int}/journal")
async def management_journal_add(request: Request, position_id: int):
    """Optional: log that you added more, trimmed, exited, or write a note. Applied to the position straight away."""
    from urllib.parse import quote

    user_id = request.state.user_id
    f = await request.form()
    with get_users_conn() as u:
        try:
            journal_mod.add_entry(u, user_id, position_id, (f.get("type") or "").strip(), (f.get("date") or "").strip(),
                                  f.get("quantity"), f.get("price"), f.get("note"))
            u.commit()
        except journal_mod.JournalError as e:
            return RedirectResponse(f"/management/{position_id}?error={quote(str(e))}#journal", status_code=303)
    return RedirectResponse(f"/management/{position_id}?saved=1#journal", status_code=303)


@router.post("/management/{position_id:int}/journal/undo")
def management_journal_undo(request: Request, position_id: int):
    with get_users_conn() as u:
        journal_mod.undo_last(u, request.state.user_id, position_id)
        u.commit()
    return RedirectResponse(f"/management/{position_id}#journal", status_code=303)


@router.post("/management/analyze-all")
def management_analyze_all(request: Request):
    """Analyse every tracked stock of this user now (the same job the daily schedule runs, ignoring 'analysed today')."""
    enqueue_insights(request.state.user_id, trigger="manual", skip_fresh_hours=0)
    return RedirectResponse("/management?analyzing=1", status_code=303)


@router.post("/management/auto-insights")
async def management_auto_insights(request: Request):
    from app.ai.providers import get_user_settings

    user_id = request.state.user_id
    on = 1 if (await request.form()).get("on") == "1" else 0
    s = get_user_settings(user_id)
    with get_users_conn() as u:
        u.execute(
            """INSERT INTO user_settings (user_id, provider, model_name, use_platform_default, auto_insights, updated_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(user_id) DO UPDATE SET auto_insights = excluded.auto_insights, updated_at = CURRENT_TIMESTAMP""",
            (user_id, s["provider"], s["model_name"], s["use_platform_default"], on),
        )
        u.commit()
    return RedirectResponse("/management", status_code=303)


@router.post("/management/{position_id}/delete")
def management_delete(request: Request, position_id: int):
    user_id = request.state.user_id
    with get_users_conn() as u:
        u.execute(
            "DELETE FROM position_snapshots WHERE position_id IN "
            "(SELECT id FROM tracked_positions WHERE id = ? AND user_id = ?)",
            (position_id, user_id),
        )
        u.execute("DELETE FROM insight_runs WHERE position_id = ? AND user_id = ?", (position_id, user_id))
        u.execute("DELETE FROM position_events WHERE position_id = ? AND user_id = ?", (position_id, user_id))
        u.execute("DELETE FROM tracked_positions WHERE id = ? AND user_id = ?", (position_id, user_id))
        u.commit()
    return RedirectResponse("/management", status_code=303)


@router.post("/management/delete-all")
def management_delete_all(request: Request):
    user_id = request.state.user_id
    with get_users_conn() as u:
        u.execute(
            "DELETE FROM position_snapshots WHERE position_id IN "
            "(SELECT id FROM tracked_positions WHERE user_id = ?)",
            (user_id,),
        )
        u.execute("DELETE FROM insight_runs WHERE user_id = ?", (user_id,))
        u.execute("DELETE FROM position_events WHERE user_id = ?", (user_id,))
        u.execute("DELETE FROM tracked_positions WHERE user_id = ?", (user_id,))
        u.commit()
    return RedirectResponse("/management", status_code=303)


# ---------- Add a position/watchlist entry manually ----------

@router.get("/management/add", response_class=HTMLResponse)
def management_add_form(request: Request):
    return templates.TemplateResponse(
        "management_add.html",
        {"request": request, "active_nav": "management", "form": {}, "today": date.today().isoformat(), "error": None},
    )


@router.get("/management/pick-stock", response_class=HTMLResponse)
def pick_stock(request: Request, q: str | None = None):
    """Same shape as /search-stocks, but results are pick buttons (not links) for use
    inside the track-a-stock forms — see app/static/js/tracking.js's selectStock()."""
    results = []
    if q and len(q.strip()) >= 1:
        like = f"%{q.strip()}%"
        with get_market_conn() as m:
            results = m.execute(
                """
                SELECT symbol, name FROM stocks
                WHERE symbol LIKE ? OR name LIKE ?
                ORDER BY (symbol LIKE ?) DESC, symbol
                LIMIT 12
                """,
                (like, like, f"%{q.strip().upper()}%"),
            ).fetchall()
    return templates.TemplateResponse("_stock_pick_results.html", {"request": request, "results": results, "q": q})


@router.get("/management/quote", response_class=HTMLResponse)
def quote_price(request: Request, symbol: str = "", date: str = "", field_id: str = "price"):
    """Suggests a buy price from our own price history — never authoritative, always
    just a starting value the user can overwrite in the same input."""
    value = ""
    if symbol and date:
        with get_market_conn() as m:
            price, _ = nearest_price_on_or_before(m, symbol, date)
        if price is not None:
            value = f"{price:.2f}"
    return templates.TemplateResponse("_price_input.html", {"request": request, "value": value, "field_id": field_id})


@router.post("/management/add", response_class=HTMLResponse)
async def management_add(request: Request):
    form_data = await request.form()
    symbol = (form_data.get("symbol") or "").strip()
    company_name = (form_data.get("company_name") or "").strip()
    anchor_type = (form_data.get("anchor_type") or "position").strip()
    anchor_date = (form_data.get("date") or "").strip() or date.today().isoformat()
    price_raw = (form_data.get("price") or "").strip()
    qty_raw = (form_data.get("quantity") or "").strip()

    form_echo = {
        "symbol": symbol, "company_name": company_name, "anchor_type": anchor_type,
        "date": anchor_date, "price": price_raw, "quantity": qty_raw,
    }

    if not symbol:
        return templates.TemplateResponse(
            "management_add.html",
            {"request": request, "active_nav": "management", "form": form_echo, "today": date.today().isoformat(),
             "error": "Pick a stock from the search results first."},
        )

    with get_market_conn() as m:
        exists = m.execute("SELECT 1 FROM stocks WHERE symbol = ?", (symbol,)).fetchone()
    if not exists:
        return templates.TemplateResponse(
            "management_add.html",
            {"request": request, "active_nav": "management", "form": form_echo, "today": date.today().isoformat(),
             "error": f'"{symbol}" isn\'t a symbol we track — pick one from the search results.'},
        )

    try:
        price = float(price_raw) if price_raw else None
    except ValueError:
        price = None
    try:
        quantity = float(qty_raw) if qty_raw else None
    except ValueError:
        quantity = None

    user_id = request.state.user_id
    with get_users_conn() as u:
        if already_tracked(u, user_id, symbol):
            return RedirectResponse("/management", status_code=303)
        create_tracked_position(u, user_id, symbol, company_name or symbol, anchor_type, anchor_date, price, quantity)
        u.commit()

    return RedirectResponse("/management", status_code=303)
