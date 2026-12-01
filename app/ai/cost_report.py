"""Numbers for Platform admin > AI cost, read from the ai_usage table (app/ai/limits.py)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.ai import limits
from app.db import get_users_conn

FEATURES = [("story", "Story (monthly)"), ("research", "Deep research"), ("chat", "AI chat"), ("briefing", "Community briefing")]

# Average tokens per call used until real calls have been logged (guesses from the size of stored outputs: replace as data comes in).
ASSUMED = {"story": (5000, 700), "research": (50000, 15000), "chat": (8000, 2000), "briefing": (6000, 2000)}


def _fmt_tokens(n: float) -> str:
    n = float(n or 0)
    return f"{n/1e6:.2f}M" if n >= 1e6 else f"{n/1e3:.1f}k" if n >= 1e3 else f"{int(n)}"


def overview(days: int = 30) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with get_users_conn() as u:
        rows = [dict(r) for r in u.execute("SELECT ts, user_id, feature, provider, model, key_kind, input_tokens tin, output_tokens tout, status FROM ai_usage WHERE ts >= ?", (since,))]
        users = {r["id"]: r["email"] for r in u.execute("SELECT id, email FROM users")}
        n_users = len(users)
        platform_users = u.execute("SELECT COUNT(*) FROM users WHERE id NOT IN (SELECT user_id FROM user_provider_keys)").fetchone()[0]
        positions = u.execute("SELECT COUNT(*) FROM tracked_positions WHERE status = 'active'").fetchone()[0]
        first = u.execute("SELECT MIN(ts) FROM ai_usage").fetchone()[0]
    ok = [r for r in rows if r["status"] == "ok"]
    plat = [r for r in ok if r["key_kind"] == "platform"]
    for r in ok:
        r["cost"] = limits.cost_usd(r["provider"], r["model"], r["tin"], r["tout"])

    def agg(items):
        return {"calls": len(items), "tin": sum(i["tin"] for i in items), "tout": sum(i["tout"] for i in items), "cost": sum(i["cost"] for i in items)}

    by_feature = []
    for key, label in FEATURES:
        a = agg([r for r in plat if r["feature"] == key])
        a.update(key=key, label=label, blocked=sum(1 for r in rows if r["status"] == "blocked" and r["feature"] == key),
                 avg_in=(a["tin"] / a["calls"]) if a["calls"] else None, avg_out=(a["tout"] / a["calls"]) if a["calls"] else None)
        by_feature.append(a)
    models: dict = {}
    for r in plat:
        models.setdefault((r["provider"], r["model"]), []).append(r)
    by_model = [{"model": f"{p or '?'} · {m or '?'}", **agg(v)} for (p, m), v in sorted(models.items(), key=lambda kv: -sum(i["cost"] for i in kv[1]))]
    daily: dict = {}
    for r in plat:
        d = daily.setdefault(r["ts"][:10], {"calls": 0, "tokens": 0, "cost": 0.0})
        d["calls"] += 1; d["tokens"] += r["tin"] + r["tout"]; d["cost"] += r["cost"]
    by_day = [{"day": k, **v} for k, v in sorted(daily.items(), reverse=True)][:31]
    peak = max((d["tokens"] for d in by_day), default=0) or 1
    for d in by_day:
        d["pct"] = round(100 * d["tokens"] / peak)
    per_user: dict = {}
    for r in plat:
        if r["user_id"] is not None:
            per_user.setdefault(r["user_id"], []).append(r)
    top_users = sorted(({"email": users.get(k, f"user {k}"), **agg(v)} for k, v in per_user.items()), key=lambda x: -x["cost"])[:15]
    own = agg([r for r in ok if r["key_kind"] == "own"])
    total = agg(plat)

    # what the limits allow at most in a month, costed with the measured average per call (an assumed average where nothing is logged yet)
    def per_call(key):
        f = next(x for x in by_feature if x["key"] == key)
        if f["calls"] >= 5:
            return f["avg_in"], f["avg_out"], "measured"
        return ASSUMED[key][0], ASSUMED[key][1], "assumed"

    scen = []
    si, so, sb = per_call("story");   scen.append(("Story", f"{positions} active stocks, one story each per month", positions, si, so, sb))
    ri, ro, rb = per_call("research"); scen.append(("Deep research", f"{platform_users} users, one report each per month", platform_users, ri, ro, rb))
    ci, co, cb = per_call("chat")
    chat_ratio = ci / (ci + co) if (ci + co) else 0.8
    wk = limits.CHAT_WEEKLY_TOKENS
    scen.append(("AI chat", f"{platform_users} users, {wk:,} tokens a week, about 4.3 weeks", platform_users * 4.3, wk * chat_ratio, wk * (1 - chat_ratio), cb))
    bi, bo, bb = per_call("briefing"); scen.append(("Community briefing", "once a week, about 4.3 a month", 4.3, bi, bo, bb))
    ceiling, scen_rows = 0.0, []
    for name, note, n, tin, tout, basis in scen:
        c = n * limits.cost_usd("gemini", "gemini-3.1-flash-lite", tin, tout)
        ceiling += c
        scen_rows.append({"name": name, "note": note, "calls": round(n, 1), "tin": tin, "tout": tout, "cost": c, "basis": basis})
    try:
        from app import fx
        inr = float(fx.rate())
    except Exception:  # noqa: BLE001
        inr = 0.0
    pi, po = limits.DEFAULT_PRICE
    return {"days": days, "by_feature": by_feature, "by_model": by_model, "by_day": by_day, "top_users": top_users, "own": own, "total": total,
            "run_rate": total["cost"] / days * 30, "ceiling": ceiling, "scen": scen_rows, "inr": inr, "price_in": pi, "price_out": po,
            "tracking_since": first, "n_users": n_users, "platform_users": platform_users, "positions": positions, "fmt": _fmt_tokens,
            "limits": [("Story", "monthly on the platform key; weekly or a second run in a month needs the user's own key"),
                       ("Deep research", f"{limits.RESEARCH_PER_MONTH} report per user per calendar month (IST)"),
                       ("AI chat", f"{limits.CHAT_WEEKLY_TOKENS:,} tokens (input + output) per user per week, resets Monday (IST)"),
                       ("Community briefing", "weekly, Monday 07:30 IST (the schedule is editable on the Data ingestion tab)")]}
