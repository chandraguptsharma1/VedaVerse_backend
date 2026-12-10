"""Durable order workflow. Money is integer paise; provider captures are reconciled server-side.

SQLite transactions own orders, task evidence and payment/refund idempotency together.
Use a persistent volume for production; never put this file on an ephemeral service disk.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import secrets
import sqlite3
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, HttpUrl, field_validator

from config import get_settings

router = APIRouter()
ROLES = [
    ("pain_point_hunter", "Aria", "Customer brief"),
    ("marketplace_map", "Leo", "Scope & quotation"),
    ("product_spec_agent", "Nova", "Acceptance specification"),
    ("gig_market_radar", "Zane", "Landing page files"),
    ("manager_agent", "Atlas", "Quality review"),
    ("revenue_monitor", "Maya", "Payment & delivery ledger"),
]


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def transaction():
    path = Path(get_settings().COMMERCE_DB_PATH).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("BEGIN IMMEDIATE")
        con.execute("CREATE TABLE IF NOT EXISTS office_orders (id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, data TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS office_payments (id TEXT PRIMARY KEY, order_id TEXT NOT NULL, provider_order TEXT UNIQUE NOT NULL, amount INTEGER NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, payment_id TEXT UNIQUE)")
        con.execute("CREATE TABLE IF NOT EXISTS office_refunds (id TEXT PRIMARY KEY, payment_id TEXT NOT NULL, amount INTEGER NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS office_audit (id INTEGER PRIMARY KEY, order_id TEXT, at TEXT NOT NULL, action TEXT NOT NULL)")
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def audit(con, oid, action):
    con.execute("INSERT INTO office_audit(order_id,at,action) VALUES(?,?,?)", (oid, now(), action))


def load(con, oid):
    row = con.execute("SELECT data FROM office_orders WHERE id=?", (oid,)).fetchone()
    if not row:
        raise HTTPException(404, "Order not found")
    return json.loads(row[0])


def save(con, order):
    order["updated_at"] = now()
    con.execute("UPDATE office_orders SET data=? WHERE id=?", (json.dumps(order), order["id"]))


def payment_totals(con, oid, mode):
    gross = con.execute("SELECT COALESCE(SUM(amount),0) FROM office_payments WHERE order_id=? AND mode=? AND state='captured'", (oid, mode)).fetchone()[0]
    refunds = con.execute("SELECT COALESCE(SUM(r.amount),0) FROM office_refunds r JOIN office_payments p ON r.payment_id=p.payment_id WHERE p.order_id=? AND p.mode=?", (oid, mode)).fetchone()[0]
    return gross, refunds


def enrich(con, order, public=False):
    result = dict(order)
    mode = order.get("payment_mode", "test")
    gross, refunds = payment_totals(con, order["id"], mode)
    result.update(paid_paise=gross - refunds, refunded_paise=refunds, balance_paise=max(0, order["price_paise"] - gross + refunds), payment_mode=mode)
    result["audit"] = [dict(r) for r in con.execute("SELECT at,action FROM office_audit WHERE order_id=? ORDER BY id DESC LIMIT 30", (order["id"],))]
    result["checkouts"] = [dict(r) for r in con.execute("SELECT id,provider_order,amount,mode,state,payment_id FROM office_payments WHERE order_id=?", (order["id"],))]
    if public:
        result.pop("tasks", None)
        result.pop("cost_paise", None)
        result.pop("audit", None)
        result.pop("review_notes", None)
        result.pop("checkouts", None)
    return result


def portal_order(con, token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = con.execute("SELECT data FROM office_orders WHERE token_hash=?", (digest,)).fetchone()
    if not row:
        raise HTTPException(404, "Invalid customer link")
    return json.loads(row[0])


def readiness():
    cfg = get_settings()
    configured = bool(cfg.RAZORPAY_KEY_ID and cfg.RAZORPAY_KEY_SECRET and cfg.RAZORPAY_WEBHOOK_SECRET)
    valid_mode = cfg.PAYMENT_MODE in ("test", "live")
    keys_match = valid_mode and cfg.RAZORPAY_KEY_ID.startswith(f"rzp_{cfg.PAYMENT_MODE}_")
    enabled = configured and keys_match and (cfg.PAYMENT_MODE == "test" or cfg.COMMERCE_PERSISTENT_DISK)
    return {"payment_mode": cfg.PAYMENT_MODE, "payments_enabled": enabled, "persistent_disk_confirmed": cfg.COMMERCE_PERSISTENT_DISK,
            "message": "Checkout ready" if enabled else "Set matching Razorpay keys, webhook secret and, for live payments, confirm a persistent commerce disk."}


class OrderCreate(BaseModel):
    customer_name: str = Field(min_length=2, max_length=100)
    customer_email: str = Field(min_length=5, max_length=200)
    business_name: str = Field(min_length=2, max_length=120)
    brief: str = Field(min_length=20, max_length=6000)
    contact_email: str = Field(min_length=5, max_length=200)
    price_paise: int = Field(strict=True, ge=10000, le=100000000)
    deposit_paise: int = Field(strict=True, ge=100, le=100000000)
    due_date: str = Field(default="", max_length=30)

    @field_validator("customer_name", "business_name", "brief")
    @classmethod
    def strip_text(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Text cannot be blank")
        return value

    @field_validator("customer_email", "contact_email")
    @classmethod
    def email(cls, value):
        import re
        if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", value):
            raise ValueError("Enter a valid email address")
        return value


@router.post("/api/office/orders")
async def create_order(body: OrderCreate):
    if body.deposit_paise > body.price_paise:
        raise HTTPException(422, "Deposit cannot exceed total")
    oid, token = secrets.token_hex(12), secrets.token_urlsafe(32)
    order = {**body.model_dump(), "id": oid, "status": "quoted", "created_at": now(), "updated_at": now(), "cost_paise": 0,
             "tasks": [{"agent_id": aid, "name": name, "title": title, "status": "queued", "output": None} for aid, name, title in ROLES],
             "qa_approved": False, "delivery_url": "", "accepted_at": None, "payment_mode": get_settings().PAYMENT_MODE, "automation_paused": False}
    with transaction() as con:
        con.execute("INSERT INTO office_orders VALUES(?,?,?)", (oid, hashlib.sha256(token.encode()).hexdigest(), json.dumps(order)))
        audit(con, oid, "Owner created quotation")
        result = enrich(con, order)
    return {"order": result, "portal_token": token}


@router.get("/api/office")
async def office_state():
    with transaction() as con:
        orders = [enrich(con, json.loads(r[0])) for r in con.execute("SELECT data FROM office_orders ORDER BY rowid DESC")]
        gross = con.execute("SELECT COALESCE(SUM(amount),0) FROM office_payments WHERE mode='live' AND state='captured'").fetchone()[0]
        refunds = con.execute("SELECT COALESCE(SUM(r.amount),0) FROM office_refunds r JOIN office_payments p ON r.payment_id=p.payment_id WHERE p.mode='live'").fetchone()[0]
        costs = sum(o["cost_paise"] for o in orders if o["payment_mode"] == "live")
        return {"orders": orders, "readiness": readiness(), "stats": {"gross_paise": gross, "refund_paise": refunds, "net_collections_paise": gross-refunds,
                "cost_paise": costs, "contribution_paise": gross-refunds-costs, "mrr_paise": 0}, "staff": [{"agent_id": a, "name": n, "role": t} for a,n,t in ROLES]}


@router.post("/api/office/orders/{oid}/customer-link")
async def rotate_link(oid: str):
    token = secrets.token_urlsafe(32)
    with transaction() as con:
        load(con, oid)
        con.execute("UPDATE office_orders SET token_hash=? WHERE id=?", (hashlib.sha256(token.encode()).hexdigest(), oid))
        audit(con, oid, "Owner rotated private customer link; old link revoked")
    return {"portal_token": token}


@router.get("/api/public/orders/{token}")
async def customer_order(token: str):
    with transaction() as con:
        return {"order": enrich(con, portal_order(con, token), public=True), "readiness": readiness()}


@router.post("/api/public/orders/{token}/accept")
async def accept_quote(token: str):
    cfg = get_settings()
    with transaction() as con:
        order = portal_order(con, token)
        if order["payment_mode"] != cfg.PAYMENT_MODE:
            raise HTTPException(409, "Order belongs to a different payment mode. Create a new quote for the current mode.")
        if not order["accepted_at"]:
            order["accepted_at"] = now()
            order["status"] = "awaiting_deposit"
            save(con, order)
            audit(con, order["id"], "Customer accepted scope and quotation")
        return {"order": enrich(con, order, public=True)}


def landing_files(order):
    """A real, deliberately narrow deliverable. No fabricated claims or client-side secrets."""
    title, brief = html.escape(order["business_name"]), html.escape(order["brief"])
    email = html.escape(order["contact_email"], quote=True)
    mailto = html.escape(quote(order["contact_email"], safe="@."), quote=True)
    page = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="description" content="{brief[:155]}"><title>{title}</title><style>
*{{box-sizing:border-box}}body{{margin:0;font:18px/1.7 system-ui,sans-serif;color:#e8edf5;background:#0c1422}}main{{max-width:1040px;margin:auto;padding:8vw 24px}}nav{{font-weight:700;color:#8de7d0}}h1{{font-size:clamp(38px,7vw,80px);line-height:1.08;letter-spacing:-.04em;max-width:900px}}p{{max-width:760px;white-space:pre-wrap;color:#c2cee0}}a{{display:inline-block;background:#8de7d0;color:#102c29;padding:16px 24px;border-radius:10px;font-weight:700;text-decoration:none}}section{{margin:70px 0;padding:32px;border:1px solid #354358;border-radius:20px}}footer{{font-size:14px;color:#a6b6ca}}a:focus-visible{{outline:3px solid white;outline-offset:5px}}
</style></head><body><main><nav>{title}</nav><h1>{title}</h1><p>{brief}</p><a href="mailto:{mailto}?subject=Business%20enquiry">Send an enquiry</a><section><h2>Let's discuss your requirements</h2><p>Email us to discuss availability, scope and pricing. The enquiry button opens your email app.</p></section><footer>Contact: {email}</footer></main></body></html>'''
    return {"index.html": page, "README.md": "# Deployment\nUpload index.html to a static host. Test mobile layout, keyboard access and the enquiry link before delivery.\nThe enquiry CTA opens an email client; this package does not include a hosted form backend.\nAll business copy comes from the approved customer brief. No sales/results guarantee.\n"}


def task_output(order, index):
    if index == 0:
        return {"kind": "brief", "business": order["business_name"], "requirements": order["brief"], "source": "customer-supplied brief", "contact": order["contact_email"], "missing": "Owner must verify copy and asset rights during QA."}
    if index == 1:
        return {"kind": "quotation", "price_paise": order["price_paise"], "deposit_paise": order["deposit_paise"], "scope": "One responsive static landing page, email enquiry CTA, HTML files and deployment handoff", "excluded": "Hosted forms, custom backend, paid ads and sales guarantees", "due_date": order["due_date"]}
    if index == 2:
        return {"kind": "specification", "acceptance": ["Business name and supplied brief visible", "Responsive viewport", "Keyboard-visible contact CTA", "Enquiry opens correct email address", "Owner verifies page in browser before delivery"], "files": ["index.html", "README.md"]}
    if index == 3:
        return {"kind": "files", "generated_by": "deterministic_landing_builder", "review_required": True, "files": landing_files(order)}
    if index == 4:
        files = order["tasks"][3]["output"]["files"]
        page = files["index.html"]
        checks = {"viewport": 'name="viewport"' in page, "contact_link": f'mailto:{quote(order["contact_email"], safe="@.")}' in page, "business_name": html.escape(order["business_name"]) in page, "no_script": "<script" not in page.lower()}
        return {"kind": "qa_report", "static_checks": checks, "static_passed": all(checks.values()), "human_review_required": True, "browser_review": "pending", "notes": "Static checks do not prove business acceptance. Preview the downloaded files and attach a preview URL."}
    return {"kind": "ledger", "source": "verified provider captures", "message": "Paid and outstanding totals are calculated live from the order ledger; no task output creates income."}


@router.post("/api/office/orders/{oid}/run")
async def run_staff(oid: str):
    # Claim one task durably. A second process cannot run the same task concurrently.
    with transaction() as con:
        order = load(con, oid)
        if order.get("automation_paused"):
            raise HTTPException(409, "Order staff are paused")
        if not order["accepted_at"] or enrich(con, order)["paid_paise"] < order["deposit_paise"]:
            raise HTTPException(409, "Customer acceptance and verified deposit are required")
        if order["status"] in ("delivered", "completed"):
            raise HTTPException(409, "Order already delivered")
        if any(t["status"] == "running" for t in order["tasks"]):
            raise HTTPException(409, "A task is already running")
        index = next((i for i,t in enumerate(order["tasks"]) if t["status"] in ("queued", "failed")), None)
        if index is None:
            return {"order": enrich(con, order)}
        task = order["tasks"][index]
        task.update(status="running", started_at=now())
        order["status"] = "in_progress"
        save(con, order)
        audit(con, oid, f'{task["name"]} started {task["title"]}')
    try:
        from events import set_agent_state
        from models import AgentStatus
        await set_agent_state(task["agent_id"], AgentStatus.WRITING_SPEC, f'Order {oid[:8]}: {task["title"]}')
        output = await asyncio.to_thread(task_output, order, index)
        with transaction() as con:
            current = load(con, oid)
            current["tasks"][index].update(status="done", output=output, completed_at=now(), worker="automated_workflow")
            if index == len(ROLES)-1:
                current["status"] = "awaiting_qa"
            save(con, current)
            audit(con, oid, f'{task["name"]} saved {task["title"]}')
            return {"order": enrich(con, current)}
    except Exception:
        with transaction() as con:
            current = load(con, oid)
            current["tasks"][index].update(status="failed", error="Worker failed. Retry this task.")
            save(con, current)
            audit(con, oid, "Task failed; owner retry required")
        raise
    finally:
        from events import set_agent_state
        from models import AgentStatus
        await set_agent_state(task["agent_id"], AgentStatus.IDLE, f'Order {oid[:8]}: output saved or retry required')


@router.post("/api/office/orders/{oid}/work")
async def work_order(oid: str):
    """Run the assigned team in dependency order. Never skip acceptance/deposit gates."""
    result = None
    for _ in ROLES:
        result = await run_staff(oid)
    return result


@router.post("/api/office/orders/{oid}/toggle")
async def toggle_order(oid: str):
    with transaction() as con:
        order = load(con, oid)
        order["automation_paused"] = not order.get("automation_paused", False)
        save(con, order)
        audit(con, oid, "Owner paused staff" if order["automation_paused"] else "Owner resumed staff")
        return {"order": enrich(con, order)}


async def order_worker():
    """The durable queue is the order ledger. Restarts resume unfinished funded orders."""
    logger = logging.getLogger("office.worker")
    while True:
        try:
            state = await office_state()
            for order in state["orders"]:
                if order["payment_mode"] != get_settings().PAYMENT_MODE or order.get("automation_paused"):
                    continue
                if order["status"] not in ("funded", "in_progress") or order["paid_paise"] < order["deposit_paise"]:
                    continue
                running = next((t for t in order["tasks"] if t["status"] == "running"), None)
                if running:
                    await recover_task(order["id"])
                # Failed tasks wait for an owner retry rather than spinning on failures.
                if any(t["status"] == "failed" for t in order["tasks"]):
                    continue
                if any(t["status"] == "queued" for t in order["tasks"]):
                    try:
                        await run_staff(order["id"])
                    except HTTPException as exc:
                        if exc.status_code != 409:
                            logger.exception("Order worker could not complete task")
        except HTTPException:
            pass  # another process owns the task, or recovery lease is not old enough
        except Exception:
            logger.exception("Order worker failed; durable queue retained")
        await asyncio.sleep(3)


@router.post("/api/office/orders/{oid}/recover")
async def recover_task(oid: str):
    with transaction() as con:
        order = load(con, oid)
        for task in order["tasks"]:
            if task["status"] == "running":
                started = datetime.fromisoformat(task["started_at"])
                if (datetime.now(timezone.utc)-started).total_seconds() < 300:
                    raise HTTPException(409, "Allow five minutes before recovering an interrupted task")
                task["status"] = "failed"
        save(con, order)
        audit(con, oid, "Owner recovered interrupted tasks")
        return {"order": enrich(con, order)}


class Review(BaseModel):
    approved: bool
    notes: str = Field(min_length=10, max_length=3000)
    preview_url: HttpUrl
    browser_checked: bool
    rights_confirmed: bool


@router.post("/api/office/orders/{oid}/review")
async def review(oid: str, body: Review):
    with transaction() as con:
        order = load(con, oid)
        if order["status"] not in ("awaiting_qa", "ready_for_delivery", "needs_revision"):
            raise HTTPException(409, "Complete all staff tasks before QA")
        if body.approved and (not body.browser_checked or not body.rights_confirmed or not order["tasks"][4]["output"]["static_passed"]):
            raise HTTPException(409, "Browser, rights and static checks must pass")
        order.update(qa_approved=body.approved, review_notes=body.notes, preview_url=str(body.preview_url), status="ready_for_delivery" if body.approved else "needs_revision")
        save(con, order)
        audit(con, oid, "Owner approved browser QA and content rights" if body.approved else "Owner requested revision: " + body.notes)
        return {"order": enrich(con, order)}


class Revision(BaseModel):
    brief: str = Field(min_length=20, max_length=6000)


@router.post("/api/office/orders/{oid}/revise")
async def revise(oid: str, body: Revision):
    with transaction() as con:
        order = load(con, oid)
        if order["status"] not in ("needs_revision", "awaiting_qa", "ready_for_delivery"):
            raise HTTPException(409, "Revision requires completed staff work")
        order.update(brief=body.brief, qa_approved=False, status="in_progress", preview_url="")
        for task in order["tasks"]:
            task.update(status="queued", output=None)
        save(con, order)
        audit(con, oid, "Owner revised scope copy and reset staff outputs")
        return {"order": enrich(con, order)}


class Delivery(BaseModel):
    url: HttpUrl


@router.post("/api/office/orders/{oid}/deliver")
async def deliver(oid: str, body: Delivery):
    with transaction() as con:
        order = load(con, oid)
        if not order["qa_approved"] or order["status"] != "ready_for_delivery" or enrich(con, order)["balance_paise"]:
            raise HTTPException(409, "Approved QA and full verified payment required")
        order.update(status="delivered", delivery_url=str(body.url), delivered_at=now())
        save(con, order)
        audit(con, oid, "Owner delivered approved package")
        return {"order": enrich(con, order)}


@router.post("/api/public/orders/{token}/complete")
async def complete(token: str):
    with transaction() as con:
        order = portal_order(con, token)
        if order["status"] != "delivered" or enrich(con, order)["balance_paise"]:
            raise HTTPException(409, "Paid delivery required")
        order.update(status="completed", completed_at=now())
        save(con, order)
        audit(con, order["id"], "Customer accepted delivery")
        return {"order": enrich(con, order, public=True)}


class Cost(BaseModel):
    amount_paise: int = Field(strict=True, ge=0, le=100000000)


@router.post("/api/office/orders/{oid}/cost")
async def cost(oid: str, body: Cost):
    with transaction() as con:
        order = load(con, oid)
        order["cost_paise"] = body.amount_paise
        save(con, order)
        audit(con, oid, f"Owner set recorded costs to {body.amount_paise} paise")
        return {"order": enrich(con, order)}


def zip_response(order):
    output = order["tasks"][3]["output"]
    if not output:
        raise HTTPException(409, "Build not ready")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in output["files"].items():
            archive.writestr(path, content)
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="order-{order["id"]}.zip"', "Cache-Control": "no-store"})


@router.get("/api/office/orders/{oid}/download")
async def owner_download(oid: str):
    with transaction() as con:
        return zip_response(load(con, oid))


@router.get("/api/public/orders/{token}/download")
async def customer_download(token: str):
    with transaction() as con:
        order = portal_order(con, token)
        if order["status"] not in ("delivered", "completed") or enrich(con, order)["balance_paise"]:
            raise HTTPException(403, "Paid, approved delivery required")
        return zip_response(order)


async def razorpay(method, path, payload=None):
    cfg = get_settings()
    if not readiness()["payments_enabled"]:
        raise HTTPException(503, readiness()["message"])
    try:
        async with httpx.AsyncClient(timeout=20, auth=(cfg.RAZORPAY_KEY_ID, cfg.RAZORPAY_KEY_SECRET)) as client:
            res = await client.request(method, "https://api.razorpay.com/v1/" + path, json=payload)
            res.raise_for_status()
            return res.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Payment provider unavailable; retry or reconcile the existing payment") from exc


@router.post("/api/public/orders/{token}/checkout")
async def checkout(token: str):
    cfg = get_settings()
    if not readiness()["payments_enabled"]:
        raise HTTPException(503, readiness()["message"])
    with transaction() as con:
        order = portal_order(con, token)
        if order["payment_mode"] != cfg.PAYMENT_MODE:
            raise HTTPException(409, "Order belongs to a different payment mode. Create a new quote for the current mode.")
        if not order["accepted_at"]:
            raise HTTPException(409, "Accept the quote first")
        state = enrich(con, order)
        if not state["balance_paise"]:
            raise HTTPException(409, "Already paid")
        # Keep deposit and balance separate. One outstanding checkout at a time.
        amount = order["deposit_paise"] - state["paid_paise"] if state["paid_paise"] < order["deposit_paise"] else state["balance_paise"]
        if state["paid_paise"] >= order["deposit_paise"] and not order["qa_approved"]:
            raise HTTPException(409, "Balance checkout opens after owner QA approval")
        pending = con.execute("SELECT * FROM office_payments WHERE order_id=? AND mode=? AND state IN ('creating','pending')", (order["id"], cfg.PAYMENT_MODE)).fetchone()
        if pending and pending["state"] == "creating":
            raise HTTPException(409, "Checkout is being created or needs owner reconciliation")
        if pending:
            return {"key": cfg.RAZORPAY_KEY_ID, "order_id": pending["provider_order"], "amount": pending["amount"], "currency": "INR", "name": order["business_name"]}
        pid = secrets.token_hex(12)
        con.execute("INSERT INTO office_payments VALUES(?,?,?,?,?,?,NULL)", (pid, order["id"], "creating_"+pid, amount, cfg.PAYMENT_MODE, "creating"))
    try:
        provider = await razorpay("POST", "orders", {"amount": amount, "currency": "INR", "receipt": pid, "notes": {"office_order_id": order["id"]}})
    except HTTPException:
        # Unknown provider outcome: do not issue another order and risk two checkouts.
        raise
    with transaction() as con:
        con.execute("UPDATE office_payments SET provider_order=?,state='pending' WHERE id=?", (provider["id"], pid))
        audit(con, order["id"], f'{cfg.PAYMENT_MODE} checkout created ({amount} paise)')
    return {"key": cfg.RAZORPAY_KEY_ID, "order_id": provider["id"], "amount": amount, "currency": "INR", "name": order["business_name"]}


def capture_payment(payment):
    if payment.get("status") != "captured" or payment.get("currency") != "INR":
        raise HTTPException(409, "Only captured INR payments are accepted")
    with transaction() as con:
        row = con.execute("SELECT * FROM office_payments WHERE provider_order=?", (payment.get("order_id"),)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown checkout")
        if row["mode"] != get_settings().PAYMENT_MODE or payment.get("amount") != row["amount"]:
            raise HTTPException(409, "Payment mode or amount mismatch")
        if row["state"] == "captured":
            if row["payment_id"] != payment["id"]:
                raise HTTPException(409, "Checkout already has a different captured payment; reconcile with provider")
            return
        order = load(con, row["order_id"])
        if order["payment_mode"] != row["mode"]:
            raise HTTPException(409, "Order payment mode mismatch")
        if not order["accepted_at"]:
            raise HTTPException(409, "Quote not accepted")
        con.execute("UPDATE office_payments SET state='captured',payment_id=? WHERE id=?", (payment["id"], row["id"]))
        if order["status"] == "awaiting_deposit":
            order["status"] = "funded"
        save(con, order)
        audit(con, order["id"], f'{row["mode"]} captured payment verified: {payment["id"]}')


class Verify(BaseModel):
    razorpay_order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$")
    razorpay_payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$")
    razorpay_signature: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/api/public/orders/{token}/verify")
async def verify(token: str, body: Verify):
    cfg = get_settings()
    with transaction() as con:
        order = portal_order(con, token)
        row = con.execute("SELECT * FROM office_payments WHERE provider_order=? AND order_id=?", (body.razorpay_order_id, order["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Checkout does not belong to this customer order")
    expected = hmac.new(cfg.RAZORPAY_KEY_SECRET.encode(), f"{row['provider_order']}|{body.razorpay_payment_id}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, body.razorpay_signature):
        raise HTTPException(401, "Invalid checkout signature")
    payment = await razorpay("GET", "payments/" + body.razorpay_payment_id)
    if payment.get("order_id") != row["provider_order"]:
        raise HTTPException(409, "Payment order mismatch")
    capture_payment(payment)
    return {"status": "verified"}


class Reconcile(BaseModel):
    payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$")


class RecoverCheckout(BaseModel):
    provider_order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$")


@router.post("/api/office/checkouts/{attempt}/recover")
async def recover_checkout(attempt: str, body: RecoverCheckout):
    provider = await razorpay("GET", "orders/" + body.provider_order_id)
    with transaction() as con:
        row = con.execute("SELECT * FROM office_payments WHERE id=?", (attempt,)).fetchone()
        if not row or row["state"] != "creating":
            raise HTTPException(409, "Checkout does not need recovery")
        if provider.get("receipt") != attempt or provider.get("currency") != "INR" or provider.get("amount") != row["amount"] or row["mode"] != get_settings().PAYMENT_MODE:
            raise HTTPException(409, "Provider checkout does not match local claim")
        con.execute("UPDATE office_payments SET provider_order=?,state='pending' WHERE id=?", (provider["id"], attempt))
        audit(con, row["order_id"], "Owner recovered provider checkout after interrupted creation")
    return {"status": "recovered"}


@router.post("/api/office/payments/reconcile")
async def reconcile(body: Reconcile):
    payment = await razorpay("GET", "payments/" + body.payment_id)
    # Resolve an unknown create response using provider receipt and our local claim.
    provider = await razorpay("GET", "orders/" + str(payment.get("order_id", "")))
    with transaction() as con:
        row = con.execute("SELECT * FROM office_payments WHERE id=?", (provider.get("receipt"),)).fetchone()
        if not row or row["amount"] != provider.get("amount") or row["mode"] != get_settings().PAYMENT_MODE:
            raise HTTPException(409, "Provider order does not match a local checkout")
        if row["state"] == "creating":
            con.execute("UPDATE office_payments SET provider_order=?,state='pending' WHERE id=?", (provider["id"], row["id"]))
    capture_payment(payment)
    return {"status": "reconciled"}


@router.post("/api/webhooks/razorpay")
async def webhook(request: Request, x_razorpay_signature: str = Header(default="")):
    cfg = get_settings()
    if not cfg.RAZORPAY_WEBHOOK_SECRET or not readiness()["payments_enabled"]:
        raise HTTPException(503, "Webhook not configured")
    raw = await request.body()
    expected = hmac.new(cfg.RAZORPAY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_razorpay_signature):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        event = json.loads(raw)
        if event.get("event") == "payment.captured":
            entity = event["payload"]["payment"]["entity"]
            # Reconcile with the authenticated provider API, not arbitrary callback fields.
            payment = await razorpay("GET", "payments/" + entity["id"])
            capture_payment(payment)
        elif event.get("event") == "refund.processed":
            entity = event["payload"]["refund"]["entity"]
            refund = await razorpay("GET", "refunds/" + entity["id"])
            with transaction() as con:
                row = con.execute("SELECT * FROM office_payments WHERE payment_id=?", (refund.get("payment_id"),)).fetchone()
                if not row:
                    raise HTTPException(409, "Capture must be reconciled before refund; webhook should retry")
                if refund.get("status") != "processed" or row["mode"] != cfg.PAYMENT_MODE:
                    raise HTTPException(409, "Refund not processed or mode mismatch")
                existing = con.execute("SELECT id FROM office_refunds WHERE id=?", (refund["id"],)).fetchone()
                if not existing:
                    refunded = con.execute("SELECT COALESCE(SUM(amount),0) FROM office_refunds WHERE payment_id=?", (refund["payment_id"],)).fetchone()[0]
                    amount = refund.get("amount", 0)
                    if not isinstance(amount, int) or amount <= 0 or refunded+amount > row["amount"]:
                        raise HTTPException(409, "Invalid refund amount")
                    con.execute("INSERT INTO office_refunds VALUES(?,?,?)", (refund["id"], refund["payment_id"], amount))
                    audit(con, row["order_id"], "Provider refund verified: " + refund["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(422, "Malformed webhook") from exc
    return {"status": "processed"}
