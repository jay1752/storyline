"""What the platform's own AI key may be used for, and what it costs.

People who bring their own API key are never limited here: their usage is logged (key_kind 'own') but costs us nothing.
People on the platform key get the FREE or the PRO allowance (PLANS below; Pro is a paid month, users.paid_until, see app/billing.py):
  - story:    automatic stories (monthly on Free for up to 10 stocks; weekly on Pro for up to 50) and manual runs (a month and a day cap)
  - research: deep research reports per calendar month (IST), a daily cap, one running at a time
  - chat:     tokens (input + output) per week (Monday to Sunday, IST) and per day
  - briefing: a system job, once a week (scheduler.py), always on the platform key
Every model call is written to ai_usage with its tokens; Platform admin > AI cost reads that table."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.db import get_users_conn

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
# Allowances on the platform key. Change a number here and every message, page and the admin cost tab follows.
PLANS = {
    "free": {"chat_week": 10_000, "chat_day": 5_000, "research_month": 1, "research_day": 1, "story_manual_month": 5, "story_manual_day": 5,
             "story_auto_max": 10, "story_weekly": False},
    "pro":  {"chat_week": 100_000, "chat_day": 30_000, "research_month": 30, "research_day": 3, "story_manual_month": 100, "story_manual_day": 5,
             "story_auto_max": 50, "story_weekly": True},
}
CHAT_WEEKLY_TOKENS = PLANS["free"]["chat_week"]       # the Free numbers, for pages that quote them
RESEARCH_PER_MONTH = PLANS["free"]["research_month"]
STORY_DAYS_PLATFORM = 30
OWN_KEY_HINT = "Add your own API key in AI settings (/settings), or upgrade to Pro (/pricing), to do this."

# USD per 1M tokens (input, output). Standard paid tier, Gemini API list prices: checked 2026-12-01 against ai.google.dev/pricing.
# Our platform key is on the free tier today, so real spend is zero until it is upgraded: this is what the same usage WOULD cost.
PRICES = {
    ("gemini", "gemini-3.1-flash-lite"): (0.25, 1.50),
}
DEFAULT_PRICE = PRICES[("gemini", "gemini-3.1-flash-lite")]   # unknown platform models are costed like the one we run


def price_for(provider: str | None, model: str | None) -> tuple[float, float]:
    return PRICES.get((provider or "", model or ""), DEFAULT_PRICE)


def cost_usd(provider, model, tin: int, tout: int) -> float:
    pi, po = price_for(provider, model)
    return (tin * pi + tout * po) / 1_000_000


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def week_start_utc(now: datetime | None = None) -> str:
    n = (now or datetime.now(IST)).astimezone(IST)
    return _utc((n - timedelta(days=n.weekday())).replace(hour=0, minute=0, second=0, microsecond=0))


def month_start_utc(now: datetime | None = None) -> str:
    n = (now or datetime.now(IST)).astimezone(IST)
    return _utc(n.replace(day=1, hour=0, minute=0, second=0, microsecond=0))


def on_platform_key(user_id: int) -> bool:
    """True when this user's AI runs on our key (their primary model uses the shared server key)."""
    from app.ai.providers import build_chain
    chain = build_chain(user_id)
    return bool(chain) and bool(chain[0].get("platform"))


def usage_of(result):
    """The RunUsage of a pydantic_ai result. `usage` is a property in the version we run (2.x) and was a method before: accept both.
    Never raises: a finished answer must not be thrown away because its token count could not be read."""
    try:
        u = getattr(result, "usage", None)
        return u() if callable(u) else u
    except Exception:  # noqa: BLE001
        return None


def record(feature: str, link: dict | None, usage=None, user_id: int | None = None, status: str = "ok") -> None:
    """Log one model call. `usage` is a pydantic_ai RunUsage (or None). Never raises: logging must not break a feature."""
    try:
        tin = int(getattr(usage, "input_tokens", 0) or 0)
        tout = int(getattr(usage, "output_tokens", 0) or 0)
        link = link or {}
        with get_users_conn() as u:
            u.execute("INSERT INTO ai_usage (user_id, feature, provider, model, key_kind, input_tokens, output_tokens, status) VALUES (?,?,?,?,?,?,?,?)",
                      (user_id, feature, link.get("provider"), link.get("model_name"), "platform" if link.get("platform") else "own", tin, tout, status))
            u.commit()
    except Exception:  # noqa: BLE001
        logger.exception("could not record AI usage")


def chat_tokens_this_week(user_id: int) -> int:
    with get_users_conn() as u:
        return u.execute("SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM ai_usage WHERE user_id = ? AND feature = 'chat' AND key_kind = 'platform' "
                         "AND status = 'ok' AND ts >= ?", (user_id, week_start_utc())).fetchone()[0]


def research_this_month(user_id: int) -> int:
    """Reports started this month that did not fail (a failed one does not use the month's report)."""
    with get_users_conn() as u:
        return u.execute("SELECT COUNT(*) FROM research_reports WHERE user_id = ? AND status != 'failed' AND created_at >= ?", (user_id, month_start_utc())).fetchone()[0]


def story_ran_recently(user_id: int, position_id: int) -> bool:
    """A story was written for this stock within the platform's monthly cadence."""
    cut = _utc(datetime.now(timezone.utc) - timedelta(days=STORY_DAYS_PLATFORM))
    with get_users_conn() as u:
        return bool(u.execute("SELECT 1 FROM position_snapshots WHERE position_id = ? AND analysis_json IS NOT NULL AND checked_at > ? LIMIT 1", (position_id, cut)).fetchone())


# ---- plans: Free or Pro on the platform key ---------------------------------------------------------------------------------------------------
def is_pro(user_id: int) -> bool:
    """A paid month is running (users.paid_until in the future), or the person is on BILLING_PRO_EMAILS (owner, testers)."""
    import os
    try:
        with get_users_conn() as u:
            r = u.execute("SELECT email, paid_until FROM users WHERE id = ?", (user_id,)).fetchone()
    except Exception:  # noqa: BLE001
        return False
    if not r:
        return False
    if (r["email"] or "").lower() in {e.strip().lower() for e in os.environ.get("BILLING_PRO_EMAILS", "").split(",") if e.strip()}:
        return True
    try:
        return bool(r["paid_until"]) and datetime.fromisoformat(r["paid_until"]) > datetime.now(timezone.utc)
    except ValueError:
        return False


def is_admin(user_id: int) -> bool:
    """The platform admin (users.is_platform_admin): no count limits on deep research or on stories run by hand."""
    try:
        with get_users_conn() as u:
            r = u.execute("SELECT is_platform_admin FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(r and r["is_platform_admin"])
    except Exception:  # noqa: BLE001
        return False


def plan_name(user_id: int) -> str:
    return "pro" if is_pro(user_id) else "free"


def caps(user_id: int) -> dict:
    return PLANS[plan_name(user_id)]


def upgrade_hint(user_id: int) -> str:
    """What to tell someone who hit a limit: Free is pointed at Pro, Pro (already at the top) only at an own key."""
    return ("Add your own API key in AI settings (/settings) for more." if is_pro(user_id)
            else "Upgrade to Pro at /pricing for far more, or add your own API key in AI settings (/settings).")


def _since(sql_where: str, user_id: int, since: str) -> int:
    with get_users_conn() as u:
        return u.execute(f"SELECT COUNT(*) FROM {sql_where}", (user_id, since)).fetchone()[0]


def day_start_utc(now: datetime | None = None) -> str:
    n = (now or datetime.now(IST)).astimezone(IST)
    return _utc(n.replace(hour=0, minute=0, second=0, microsecond=0))


def chat_tokens_today(user_id: int) -> int:
    with get_users_conn() as u:
        return u.execute("SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM ai_usage WHERE user_id = ? AND feature = 'chat' AND key_kind = 'platform' "
                         "AND status = 'ok' AND ts >= ?", (user_id, day_start_utc())).fetchone()[0]


def chat_block_reason(user_id: int) -> str | None:
    """None when chat may run on the platform key, else the message to show."""
    c = caps(user_id)
    if chat_tokens_this_week(user_id) >= c["chat_week"]:
        return f"You've used this week's {c['chat_week']:,} chat tokens on the platform's AI key. It resets on Monday. " + upgrade_hint(user_id)
    if chat_tokens_today(user_id) >= c["chat_day"]:
        return f"You've used today's {c['chat_day']:,} chat tokens on the platform's AI key. It resets at midnight IST. " + upgrade_hint(user_id)
    return None


def research_today(user_id: int) -> int:
    return _since("research_reports WHERE user_id = ? AND status != 'failed' AND created_at >= ?", user_id, day_start_utc())


def research_running(user_id: int) -> bool:
    with get_users_conn() as u:
        return bool(u.execute("SELECT 1 FROM research_reports WHERE user_id = ? AND status IN ('queued','running') LIMIT 1", (user_id,)).fetchone())


def research_block_reason(user_id: int) -> str | None:
    if is_admin(user_id):  # no month or day cap; still one report at a time
        return "One report is still being written. Start the next when it finishes." if research_running(user_id) else None
    c = caps(user_id)
    if research_this_month(user_id) >= c["research_month"]:
        n = c["research_month"]
        return f"You've used this month's {n} deep research report{'s' if n != 1 else ''} on the platform's AI key. It resets on the 1st. " + upgrade_hint(user_id)
    if research_today(user_id) >= c["research_day"]:
        return f"You've started today's {c['research_day']} deep research report{'s' if c['research_day'] != 1 else ''} on the platform's AI key. Try again tomorrow. " + upgrade_hint(user_id)
    if research_running(user_id):
        return "One report is still being written. Start the next when it finishes."
    return None


def story_manual_count(user_id: int, since: str) -> int:
    """Manual story runs started since `since` that did not fail."""
    return _since("insight_runs WHERE user_id = ? AND trigger = 'manual' AND status != 'failed' AND started_at >= ?", user_id, since)


def story_block_reason(user_id: int) -> str | None:
    if is_admin(user_id):
        return None
    c = caps(user_id)
    if story_manual_count(user_id, month_start_utc()) >= c["story_manual_month"]:
        return f"You've used this month's {c['story_manual_month']} manual stories on the platform's AI key. It resets on the 1st. " + upgrade_hint(user_id)
    if story_manual_count(user_id, day_start_utc()) >= c["story_manual_day"]:
        return f"You've used today's {c['story_manual_day']} manual stories on the platform's AI key. Try again tomorrow. " + upgrade_hint(user_id)
    return None


def usage_summary(user_id: int) -> dict:
    """What this person has used against their allowance (platform key), for the Plan card."""
    c = caps(user_id)
    return {"plan": plan_name(user_id), "caps": c, "admin": is_admin(user_id),
            "chat_week": chat_tokens_this_week(user_id), "chat_day": chat_tokens_today(user_id),
            "research_month": research_this_month(user_id), "story_month": story_manual_count(user_id, month_start_utc())}
