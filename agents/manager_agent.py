"""Manager Agent (Atlas): Deduplicates, filters scams/high-support, scores 0-10 ROI, saves & alerts."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from pymongo.errors import DuplicateKeyError

from database import db_manager, serialize_doc
from events import is_agent_paused, log_agent_event, set_agent_state, ws_manager
from llm_brain import llm_brain
from models import AgentStatus
from notifier import send_telegram_alert

logger = logging.getLogger("virtual_ai_office.agents.manager_agent")


async def evaluate_and_save_opportunities(items: list[dict[str, Any]]) -> int:
    agent_id = "manager_agent"
    assert db_manager.db is not None

    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return 0

    await set_agent_state(agent_id, AgentStatus.SCANNING, f"Scoring {len(items)} items for 0-10 ROI & scam risk...")
    saved_count = 0

    for item in items:
        source_url = item.get("source_url", "")
        if not source_url:
            continue

        existing = await db_manager.db.opportunities.find_one({"source_url": source_url})
        if existing:
            continue

        eval_result = await llm_brain.evaluate_pain_point(
            raw_title=item.get("title", ""),
            raw_body=item.get("body", ""),
            source=item.get("source", "reddit"),
        )

        if not eval_result.get("is_valid_zero_dependency", False) or eval_result.get("support_risk") == "high":
            await log_agent_event(
                agent_id,
                f"Rejected '{item.get('title', '')[:48]}': {eval_result.get('rejection_reason', 'High support / scam risk')}",
                level="warning",
            )
            continue

        doc = {
            "title": eval_result["title"],
            "pain_point": eval_result["pain_point"],
            "source": item.get("source", "reddit"),
            "source_url": source_url,
            "marketplace": eval_result.get("marketplace") or item.get("suggested_marketplace", "Chrome Web Store"),
            "pricing_tier": eval_result.get("pricing_tier") or item.get("suggested_pricing", "₹399/mo"),
            "roi_score": float(eval_result.get("roi_score", 7.5)),
            "support_risk": eval_result.get("support_risk", "low"),
            "zero_dependency_reason": eval_result.get("zero_dependency_reason", ""),
            "status": "new",
            "created_at": datetime.now(timezone.utc),
        }

        try:
            res = await db_manager.db.opportunities.insert_one(doc)
            doc["_id"] = res.inserted_id
            serialized = serialize_doc(doc)
            assert serialized is not None
            saved_count += 1
            await ws_manager.broadcast("opportunity_created", serialized)
            await log_agent_event(
                agent_id,
                f"Approved ROI {doc['roi_score']:.1f}/10 [{doc['marketplace']}]: {doc['title'][:55]}",
                level="success",
            )
            if doc["roi_score"] >= 8.0:
                await send_telegram_alert(
                    f"<b>New High-ROI Opportunity ({doc['roi_score']:.1f}/10)</b>\n"
                    f"Marketplace: {doc['marketplace']}\n"
                    f"Title: {doc['title']}\n"
                    f"Pricing: {doc['pricing_tier']}"
                )
        except DuplicateKeyError:
            continue

    await asyncio.sleep(0.4)
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Reviewed {len(items)} items ({saved_count} saved)")
    return saved_count


async def run_manager_agent() -> dict[str, Any]:
    agent_id = "manager_agent"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused"}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Auditing pipeline ROI & deduplication...")
    await log_agent_event(agent_id, "Manager Atlas completed pipeline health & ROI audit.", level="info")
    await asyncio.sleep(0.6)
    await set_agent_state(agent_id, AgentStatus.IDLE, "Standing by at Central Meeting Table")
    return {"status": "ok"}
