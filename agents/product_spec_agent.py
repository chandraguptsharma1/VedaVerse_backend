"""Product Spec Agent (Nova): Generates complete weekend MVP blueprint, architecture & SEO listing copy."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId

from database import db_manager, serialize_doc
from events import is_agent_paused, log_agent_event, send_team_message, set_agent_state, ws_manager
from llm_brain import llm_brain
from models import AgentStatus
from notifier import send_telegram_alert


def _id_query(item_id: str) -> dict[str, Any]:
    if ObjectId.is_valid(item_id):
        return {"_id": ObjectId(item_id)}
    return {"_id": item_id}


async def generate_spec_for_opportunity(opportunity_id: str) -> Optional[dict[str, Any]]:
    agent_id = "product_spec_agent"
    assert db_manager.db is not None

    opp = await db_manager.db.opportunities.find_one(_id_query(opportunity_id))
    if not opp:
        return None

    existing = await db_manager.db.product_specs.find_one({"opportunity_id": str(opp["_id"])})
    if existing:
        return serialize_doc(existing)

    await set_agent_state(
        agent_id,
        AgentStatus.WRITING_SPEC,
        f"Drafting Weekend MVP Spec: {opp.get('title', '')[:35]}...",
    )
    await log_agent_event(agent_id, f"Generating MVP architecture & SEO listing for '{opp.get('title', '')[:48]}'")

    spec_data = await llm_brain.generate_mvp_spec(opp)
    await asyncio.sleep(0.8)

    doc = {
        "opportunity_id": str(opp["_id"]),
        "product_name": spec_data["product_name"],
        "tagline": spec_data["tagline"],
        "marketplace": spec_data.get("marketplace", opp.get("marketplace", "Chrome Web Store")),
        "pricing_model": spec_data.get("pricing_model", opp.get("pricing_tier", "₹399/mo")),
        "mvp_features": spec_data.get("mvp_features", []),
        "tech_stack": spec_data.get("tech_stack", []),
        "architecture_summary": spec_data.get("architecture_summary", ""),
        "weekend_build_plan": spec_data.get("weekend_build_plan", []),
        "seo_listing_title": spec_data.get("seo_listing_title", ""),
        "seo_listing_description": spec_data.get("seo_listing_description", ""),
        "generated_by": spec_data.get("generated_by", "template"),
        "created_at": datetime.now(timezone.utc),
    }

    res = await db_manager.db.product_specs.insert_one(doc)
    doc["_id"] = res.inserted_id
    await db_manager.db.opportunities.update_one(_id_query(opportunity_id), {"$set": {"status": "spec_ready"}})

    serialized = serialize_doc(doc)
    assert serialized is not None
    await ws_manager.broadcast("spec_created", serialized)
    await log_agent_event(
        agent_id,
        f"Completed Weekend MVP Blueprint: {doc['product_name']} ({doc['marketplace']})",
        level="success",
    )
    await send_telegram_alert(
        f"<b>Weekend MVP Spec Ready</b>\n"
        f"Product: {doc['product_name']}\n"
        f"Marketplace: {doc['marketplace']}\n"
        f"Pricing: {doc['pricing_model']}"
    )
    await send_team_message(
        from_agent=agent_id,
        to_agent="manager_agent",
        topic="spec_ready",
        content=f"Weekend MVP Spec ready for '{doc['product_name']}' ({doc['marketplace']}). Maya, ready to track once deployed.",
    )
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Spec ready: {doc['product_name']}")
    return serialized


async def run_product_spec_agent() -> dict[str, Any]:
    agent_id = "product_spec_agent"
    assert db_manager.db is not None

    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused"}

    cursor = db_manager.db.opportunities.find({"status": "new"}).sort("roi_score", -1).limit(1)
    top_opps = await cursor.to_list(length=1)
    if not top_opps:
        await set_agent_state(agent_id, AgentStatus.IDLE, "Waiting for approved opportunities")
        return {"status": "ok", "message": "No pending opportunities"}

    spec = await generate_spec_for_opportunity(str(top_opps[0]["_id"]))
    return {"status": "ok", "spec_id": spec.get("id") if spec else None}
