"""Revenue & Uptime Monitor Agent (Maya): Pings live product URLs & processes sale webhooks."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from database import db_manager, serialize_doc
from events import is_agent_paused, log_agent_event, set_agent_state, ws_manager
from models import AgentStatus
from notifier import send_telegram_alert


async def check_all_live_products() -> dict[str, Any]:
    agent_id = "revenue_monitor"
    assert db_manager.db is not None

    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused", "checked": 0}

    products = await db_manager.db.live_products.find().to_list(length=50)
    if not products:
        await set_agent_state(agent_id, AgentStatus.IDLE, "No live product URLs added yet")
        return {"status": "ok", "checked": 0}

    await set_agent_state(agent_id, AgentStatus.SCANNING, f"Pinging {len(products)} live product URLs...")
    checked = 0

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        for prod in products:
            url = prod.get("health_url", "")
            status = "offline"
            latency_ms = None
            start = time.perf_counter()
            try:
                resp = await client.get(url)
                latency_ms = int((time.perf_counter() - start) * 1000)
                if 200 <= resp.status_code < 400:
                    status = "degraded" if latency_ms > 2500 else "online"
                else:
                    status = "degraded"
            except Exception:
                status = "offline"

            now = datetime.now(timezone.utc)
            await db_manager.db.live_products.update_one(
                {"_id": prod["_id"]},
                {"$set": {"status": status, "latency_ms": latency_ms, "last_checked": now}},
            )
            updated = await db_manager.db.live_products.find_one({"_id": prod["_id"]})
            if updated:
                await ws_manager.broadcast("product_updated", serialize_doc(updated))
            checked += 1

    await log_agent_event(agent_id, f"Uptime check complete for {checked} live products.", level="info")
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Monitoring {checked} live products")
    return {"status": "ok", "checked": checked}


async def record_revenue_event(
    product_name: str,
    amount_inr: float,
    provider: str = "other",
    event_type: str = "subscription",
    customer_hint: str = "anonymous",
) -> dict[str, Any]:
    agent_id = "revenue_monitor"
    assert db_manager.db is not None

    doc = {
        "product_name": product_name,
        "provider": provider,
        "event_type": event_type,
        "amount_inr": float(amount_inr),
        "currency": "INR",
        "customer_hint": customer_hint,
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.revenue_events.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    assert serialized is not None

    stats = await compute_revenue_stats()
    await ws_manager.broadcast(
        "revenue_event",
        {"event": serialized, "stats": stats},
    )
    await log_agent_event(
        agent_id,
        f"New {event_type}: +₹{amount_inr:.0f} from {product_name} ({provider})!",
        level="success",
    )
    await send_telegram_alert(
        f"<b>New Sale! +₹{amount_inr:.0f}</b>\nProduct: {product_name}\nProvider: {provider}\nLive MRR: ₹{stats['mrr_inr']:.0f}"
    )

    await set_agent_state(agent_id, AgentStatus.CELEBRATING_SALE, f"+₹{amount_inr:.0f} {product_name}!")
    asyncio.create_task(_reset_celebration_after_delay(agent_id))
    return {"event": serialized, "stats": stats}


async def _reset_celebration_after_delay(agent_id: str) -> None:
    await asyncio.sleep(5.0)
    if not await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.IDLE, "Watching live product URLs & sale webhooks")


async def compute_revenue_stats() -> dict[str, Any]:
    assert db_manager.db is not None
    events = await db_manager.db.revenue_events.find().to_list(length=500)
    total_inr = sum(float(e.get("amount_inr", 0.0)) for e in events)
    mrr_inr = sum(
        float(e.get("amount_inr", 0.0))
        for e in events
        if e.get("event_type", "subscription") == "subscription"
    )
    return {
        "mrr_inr": round(mrr_inr, 2),
        "total_revenue_inr": round(total_inr, 2),
        "sales_count": len(events),
    }
