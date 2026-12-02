"""Tenetfolio Pro: a prepaid plan taken through Razorpay (UPI, cards, netbanking), the same set-up as Tender Board and JobTrail.

Pro raises the AI allowance on the platform key (see PLANS in app/ai/limits.py). Plans are prepaid for 1, 3 or 12 months and never renew by themselves.
Billing is off until RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are set: then nobody can buy, and everyone stays on the Free allowance.
Payment is confirmed two ways that agree: the signed result the browser gets back from Razorpay Checkout, and Razorpay's signed webhook (the one to
trust if the person closes the tab). The amount is always the one stored when the order was created, never one the browser sends.
Settings: RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, RAZORPAY_WEBHOOK_SECRET; BILLING_PRO_EMAILS (comma-separated sign-in emails that always have Pro: owner, testers)."""
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.ai import limits
from app.db import get_users_conn
from app.templates_config import templates

logger = logging.getLogger(__name__)
router = APIRouter()

ORDERS_URL = "https://api.razorpay.com/v1/orders"
MONTH_DAYS = 30
PRICE_INR = {1: 299, 3: 799, 12: 2999}     # rupees, tax included; 3 and 12 months are discounted from 299 a month
SITE = "https://tenetfolio.com"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def enabled() -> bool:
    return bool(_env("RAZORPAY_KEY_ID") and _env("RAZORPAY_KEY_SECRET"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(v):
    try:
        d = datetime.fromisoformat(v) if v else None
        return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def status(user_id: int) -> dict:
    """Where this person stands: plan (free/pro), when a paid period ends, and the buy options."""
    with get_users_conn() as u:
        r = u.execute("SELECT paid_until FROM users WHERE id = ?", (user_id,)).fetchone()
    paid = _parse(r["paid_until"]) if r else None
    now = _now()
    return {"plan": limits.plan_name(user_id), "enabled": enabled(), "paid_until": paid.date().isoformat() if paid and paid > now else None,
            "days_left": (paid - now).days + 1 if paid and paid > now else 0,
            "options": [{"months": m, "price": p, "per_month": round(p / m)} for m, p in PRICE_INR.items()]}


def _sign_ok(secret: str, message: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def fulfil(order_id: str, payment_id: str, paid_amount: int | None = None):
    """Mark an order paid and extend the person's Pro period, once however many times this is called. Returns the order row or None."""
    with get_users_conn() as u:
        try:
            u.execute("BEGIN IMMEDIATE")
            row = u.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            if row is None or (paid_amount is not None and paid_amount != row["amount"]):
                u.execute("ROLLBACK")
                return None
            if row["status"] != "paid":
                now = _now()
                cur = u.execute("SELECT paid_until FROM users WHERE id = ?", (row["user_id"],)).fetchone()
                current = _parse(cur["paid_until"]) if cur else None
                start = current if current and current > now else now          # paying early adds to what is left
                until = start + timedelta(days=MONTH_DAYS * row["months"])
                u.execute("UPDATE payments SET status='paid', payment_id=?, paid_at=? WHERE order_id=?", (payment_id, now.isoformat(), order_id))
                u.execute("UPDATE users SET paid_until=? WHERE id=?", (until.isoformat(), row["user_id"]))
            u.execute("COMMIT")
            return dict(row)
        except Exception:
            try:
                u.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise


def _same_origin(request: Request) -> None:
    o = request.headers.get("origin") or request.headers.get("referer")
    if o and urlparse(o).hostname != request.url.hostname:
        raise HTTPException(403, "Cross-site request refused.")


def _row_view(request: Request) -> dict:
    return {"request": request, "active_nav": "", "site": SITE, "user": request.state.user}


@router.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    from app.routes.google_auth import google_enabled
    uid = request.state.user_id
    ctx = _row_view(request)
    ctx.update(cta_href="/auth/google" if google_enabled() else "/login", plans=limits.PLANS, st=status(uid) if uid else None,
               options=[{"months": m, "price": p, "per_month": round(p / m)} for m, p in PRICE_INR.items()], billing_on=enabled(),
               key_id=_env("RAZORPAY_KEY_ID") if enabled() else "", email=(request.state.user["email"] if uid else ""))
    return templates.TemplateResponse("pricing.html", ctx)


@router.get("/billing/status")
def billing_status(request: Request):
    return status(request.state.user_id)


@router.post("/billing/order")
async def create_order(request: Request):
    _same_origin(request)
    uid = request.state.user_id
    if not enabled():
        raise HTTPException(503, "Payments are not switched on yet.")
    with get_users_conn() as u:
        recent = u.execute("SELECT COUNT(*) FROM payments WHERE user_id=? AND created_at>?", (uid, (_now() - timedelta(hours=1)).isoformat())).fetchone()[0]
    if recent >= 10:
        raise HTTPException(429, "Too many attempts. Try again in a while.")
    try:
        months = int((await request.json()).get("months") or 1)
    except Exception:  # noqa: BLE001
        months = 1
    if months not in PRICE_INR:
        raise HTTPException(422, "Choose 1, 3 or 12 months.")
    amount = PRICE_INR[months] * 100
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(ORDERS_URL, auth=(_env("RAZORPAY_KEY_ID"), _env("RAZORPAY_KEY_SECRET")),
                              json={"amount": amount, "currency": "INR", "receipt": f"tf{uid}-{int(time.time())}",
                                    "notes": {"app": "tenetfolio", "user_id": str(uid), "months": str(months)}})
    if r.status_code != 200:
        logger.error("razorpay order failed: %s %s", r.status_code, r.text[:200])
        raise HTTPException(502, "The payment service did not respond. Please try again in a minute.")
    order_id = r.json()["id"]
    with get_users_conn() as u:
        u.execute("INSERT INTO payments (order_id, user_id, months, amount, created_at) VALUES (?,?,?,?,?)", (order_id, uid, months, amount, _now().isoformat()))
        u.commit()
    return {"key_id": _env("RAZORPAY_KEY_ID"), "order_id": order_id, "amount": amount, "currency": "INR", "name": "Tenetfolio",
            "description": f"Tenetfolio Pro, {months} month{'s' if months > 1 else ''}", "email": request.state.user["email"]}


@router.post("/billing/verify")
async def verify_payment(request: Request):
    _same_origin(request)
    b = await request.json()
    order_id, payment_id, sig = (str(b.get(k) or "") for k in ("razorpay_order_id", "razorpay_payment_id", "razorpay_signature"))
    if not _sign_ok(_env("RAZORPAY_KEY_SECRET"), f"{order_id}|{payment_id}".encode(), sig):
        raise HTTPException(400, "We could not confirm that payment. If money left your account it will be matched automatically.")
    row = fulfil(order_id, payment_id)
    if row is None or row["user_id"] != request.state.user_id:
        raise HTTPException(404, "That payment was not found.")
    return status(request.state.user_id)


@router.post("/billing/webhook")
async def webhook(request: Request):
    raw = await request.body()
    secret = _env("RAZORPAY_WEBHOOK_SECRET")
    if not secret or not _sign_ok(secret, raw, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(400, "Bad signature.")
    event = json.loads(raw or b"{}")
    if event.get("event") in ("payment.captured", "order.paid"):
        pay = ((event.get("payload") or {}).get("payment") or {}).get("entity") or {}
        if pay.get("status") == "captured" and pay.get("order_id"):
            fulfil(pay["order_id"], pay.get("id") or "", pay.get("amount"))   # orders of the other apps on this Razorpay account are not ours: ignored
    return {"ok": True}
