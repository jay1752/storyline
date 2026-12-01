"""What the platform's own AI key may be used for, and what it costs.

People who bring their own API key are never limited here: their usage is logged (key_kind 'own') but costs us nothing.
People on the platform key get:
  - story:    one automatic story per stock per month; weekly runs and extra manual runs need their own key
  - research: one deep research report per calendar month (IST)
  - chat:     CHAT_WEEKLY_TOKENS tokens (input + output) per week, Monday to Sunday (IST)
  - briefing: a system job, once a week (scheduler.py), always on the platform key
Every model call is written to ai_usage with its tokens; Platform admin > AI cost reads that table."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.db import get_users_conn

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
CHAT_WEEKLY_TOKENS = 10_000
RESEARCH_PER_MONTH = 1
STORY_DAYS_PLATFORM = 30
OWN_KEY_HINT = "Add your own API key in AI settings (/settings) to do this."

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
