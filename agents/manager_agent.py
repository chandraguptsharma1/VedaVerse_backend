"""Manager Agent (Atlas): Deduplicates, filters scams/high-support, scores 0-10 ROI, coordinates team syncs."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from pymongo.errors import DuplicateKeyError

from database import db_manager, serialize_doc
from events import (
    DEFAULT_AGENTS,
    get_active_mission,
    is_agent_paused,
    log_agent_event,
    send_team_message,
    set_agent_state,
    ws_manager,
)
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

    active_mission = await get_active_mission()
    mission_focus = active_mission.get("goal", "") if active_mission else ""

    await set_agent_state(agent_id, AgentStatus.SCANNING, f"Scoring {len(items)} items for 0-10 ROI & scam risk...")
    saved_count = 0
    top_for_spec_id: Optional[str] = None
    top_for_spec_score = 0.0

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
            mission_focus=mission_focus,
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
            "market_research": item.get("market_research"),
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
            leo_verdict = (doc.get("market_research") or {}).get("verdict")
            if doc["roi_score"] >= 8.5 and leo_verdict != "weak" and doc["roi_score"] > top_for_spec_score:
                top_for_spec_score = doc["roi_score"]
                top_for_spec_id = serialized["id"]

            if doc["roi_score"] >= 8.0:
                await send_telegram_alert(
                    f"<b>New High-ROI Opportunity ({doc['roi_score']:.1f}/10)</b>\n"
                    f"Marketplace: {doc['marketplace']}\n"
                    f"Title: {doc['title']}\n"
                    f"Pricing: {doc['pricing_tier']}"
                )
        except DuplicateKeyError:
            continue

    # Autonomous handoff: Atlas delegates top >=8.5 ROI opportunity to Nova
    if top_for_spec_id and not await is_agent_paused("product_spec_agent"):
        await send_team_message(
            from_agent=agent_id,
            to_agent="product_spec_agent",
            topic="spec_handoff",
            content=f"High-ROI ({top_for_spec_score:.1f}/10) opportunity approved. Nova, please draft the Weekend MVP Spec.",
            mission_id=active_mission.get("id") if active_mission else None,
        )
        from agents.product_spec_agent import generate_spec_for_opportunity

        asyncio.create_task(generate_spec_for_opportunity(top_for_spec_id))

    await asyncio.sleep(0.4)
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Reviewed {len(items)} items ({saved_count} saved)")
    return saved_count


async def run_team_meeting_sync(
    mission_goal: Optional[str] = None,
    mission_id: Optional[str] = None,
    auto_generate_spec: bool = True,
) -> dict[str, Any]:
    """Gather all non-paused agents at the Central Meeting Table and run a live Gemini collaboration sync."""
    assert db_manager.db is not None
    active_mission = await get_active_mission()
    goal = (mission_goal or (active_mission.get("goal") if active_mission else "") or "Find the highest-ROI zero-dependency product we can build this weekend.").strip()
    m_id = mission_id or (active_mission.get("id") if active_mission else None)

    # 1. Gather non-paused agents at the Central Meeting Table
    active_ids: list[str] = []
    for ag in DEFAULT_AGENTS:
        aid = ag["agent_id"]
        if not await is_agent_paused(aid):
            active_ids.append(aid)
            await set_agent_state(aid, AgentStatus.DELIVERING_REPORT, f"Team Sync: {goal[:42]}...")

    await log_agent_event("manager_agent", f"Convened Team Sync at Meeting Table: '{goal[:65]}'", level="info")

    # 2. Load live studio context
    opportunities = [
        serialize_doc(o)
        for o in await db_manager.db.opportunities.find().sort("created_at", -1).limit(8).to_list(length=8)
    ]
    quick_leads = [
        serialize_doc(q)
        for q in await db_manager.db.quick_leads.find().sort("created_at", -1).limit(5).to_list(length=5)
    ]
    live_products = [
        serialize_doc(p)
        for p in await db_manager.db.live_products.find().sort("created_at", -1).limit(10).to_list(length=10)
    ]
    from agents.revenue_monitor import compute_revenue_stats

    stats = await compute_revenue_stats()

    # 3. Run multi-agent Gemini collaboration
    collab = await llm_brain.run_team_collaboration(
        mission_goal=goal,
        opportunities=[o for o in opportunities if o],
        quick_leads=[q for q in quick_leads if q],
        live_products=[p for p in live_products if p],
        stats=stats,
    )

    # 4. Broadcast each agent's contribution sequentially for live 3D collaboration feel
    speaker_turns = [
        ("pain_point_hunter", "manager_agent", "research", collab.get("aria_insight", "")),
        ("marketplace_map", "manager_agent", "strategy", collab.get("leo_strategy", "")),
        ("gig_market_radar", "manager_agent", "radar", collab.get("zane_radar", "")),
        ("revenue_monitor", "manager_agent", "ops", collab.get("maya_ops", "")),
        ("manager_agent", "all", "decision", collab.get("atlas_decision", "")),
    ]
    messages: list[dict[str, Any]] = []
    for from_ag, to_ag, topic, text in speaker_turns:
        if not text:
            continue
        msg = await send_team_message(from_ag, to_ag, topic, text, mission_id=m_id)
        messages.append(msg)
        await asyncio.sleep(0.55)

    # 5. Save any new mission-tailored opportunity proposed during the meeting
    created_opp: Optional[dict[str, Any]] = None
    prop = collab.get("proposed_opportunity")
    if isinstance(prop, dict) and prop.get("is_valid_zero_dependency"):
        opp_doc = {
            "title": prop["title"],
            "pain_point": prop["pain_point"],
            "source": "vedaverse:team_sync",
            "source_url": f"vedaverse://mission/{uuid.uuid4().hex[:12]}",
            "marketplace": prop.get("marketplace", "Chrome Web Store"),
            "pricing_tier": prop.get("pricing_tier", "₹399/mo"),
            "roi_score": float(prop.get("roi_score", 8.5)),
            "support_risk": prop.get("support_risk", "low"),
            "zero_dependency_reason": prop.get("zero_dependency_reason", ""),
            "status": "approved",
            "created_at": datetime.now(timezone.utc),
        }
        res = await db_manager.db.opportunities.insert_one(opp_doc)
        opp_doc["_id"] = res.inserted_id
        created_opp = serialize_doc(opp_doc)
        if created_opp:
            await ws_manager.broadcast("opportunity_created", created_opp)
            if auto_generate_spec and not await is_agent_paused("product_spec_agent"):
                from agents.product_spec_agent import generate_spec_for_opportunity

                asyncio.create_task(generate_spec_for_opportunity(created_opp["id"]))

    # 6. Update mission summary if tied to a mission record
    if m_id:
        from bson import ObjectId

        q = {"_id": ObjectId(m_id)} if ObjectId.is_valid(m_id) else {"_id": m_id}
        await db_manager.db.missions.update_one(
            q,
            {"$set": {"summary": collab.get("atlas_decision", ""), "status": "active"}},
        )
        updated_m = await db_manager.db.missions.find_one(q)
        if updated_m:
            await ws_manager.broadcast("mission_updated", serialize_doc(updated_m))

    await log_agent_event("manager_agent", f"Team Sync complete: {collab.get('atlas_decision', '')[:70]}", level="success")
    await send_telegram_alert(
        f"<b>VedaVerse Team Sync Complete</b>\n"
        f"Mission: {goal[:100]}\n"
        f"Decision: {collab.get('atlas_decision', '')}"
    )

    # 7. Return agents smoothly to their desks (except Nova if she's drafting a spec)
    for aid in active_ids:
        if aid == "product_spec_agent" and created_opp and auto_generate_spec:
            continue
        await set_agent_state(aid, AgentStatus.IDLE, "Returning to workstation after Team Sync")

    return {
        "status": "ok",
        "goal": goal,
        "decision": collab.get("atlas_decision", ""),
        "messages": messages,
        "created_opportunity": created_opp,
    }


async def run_manager_agent() -> dict[str, Any]:
    agent_id = "manager_agent"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused"}

    return await run_team_meeting_sync()


async def run_master_manager_cycle() -> dict[str, Any]:
    """Master Manager (Atlas) Autopilot: coordinates Discovery -> Spec -> Coding Lab .zip -> Telegram Action Brief."""
    assert db_manager.db is not None
    await set_agent_state("manager_agent", AgentStatus.SCANNING, "Atlas Autopilot: coordinating all departments...")
    actions_for_founder: list[str] = []

    # 1. Ensure top high-ROI opportunity has a Spec AND a built .zip package
    opps = await db_manager.db.opportunities.find().sort("roi_score", -1).limit(5).to_list(length=5)
    for opp_raw in opps:
        opp = serialize_doc(opp_raw)
        if not opp or opp.get("status") == "dismissed":
            continue
        spec = serialize_doc(await db_manager.db.product_specs.find_one({"opportunity_id": opp["id"]}))
        if not spec and opp.get("roi_score", 0) >= 8.0:
            from agents.product_spec_agent import generate_spec_for_opportunity

            spec = await generate_spec_for_opportunity(opp["id"])
        if spec:
            build = serialize_doc(await db_manager.db.coding_builds.find_one({"spec_id": spec["id"]}))
            if not build:
                from agents.coding_department import build_product_from_spec

                build = await build_product_from_spec(spec["id"])
            if build and build.get("sellable"):
                actions_for_founder.append(
                    f"1) Product passed checks (.zip): {build['product_name']} ({opp.get('marketplace')}, {opp.get('pricing_tier')})\n"
                    f"   Download /api/coding/download/{spec['id']} -> test it yourself, then list it."
                )
            elif build:
                errs = "; ".join((build.get("validation") or {}).get("errors", [])[:2]) or "generic template"
                actions_for_founder.append(
                    f"1) Build NOT sellable yet: {build['product_name']} ({build.get('generated_by', 'template')}; {errs})"
                )
            break

    # 2. Advance 1 RellyBee / Media item if waiting
    media_jobs = await db_manager.db.media_jobs.find().sort("created_at", -1).limit(5).to_list(length=5)
    pending_media = [serialize_doc(j) for j in media_jobs if j and j.get("stage") != "scheduled"]
    if pending_media:
        from agents.media_department import advance_media_job

        adv = await advance_media_job(pending_media[0]["id"])
        if adv:
            actions_for_founder.append(
                f"2) Media Dept: '{adv['title'][:45]}' -> stage: {adv['stage']}"
            )

    # 3. Check RellyBee human approvals
    rb_projs = await db_manager.db.rellybee_projects.find({"stage": "human_approval"}).limit(3).to_list(length=3)
    if rb_projs:
        actions_for_founder.append(
            f"3) RellyBee Approval Needed: {len(rb_projs)} video(s) waiting for your publish approval."
        )

    from agents.revenue_monitor import compute_revenue_stats

    stats = await compute_revenue_stats()
    summary_lines = "\n".join(actions_for_founder) if actions_for_founder else "All departments idle — no pending founder action right now."
    brief = (
        f"<b>Atlas (Manager) — Your Action Brief</b>\n"
        f"Live MRR: ₹{stats.get('mrr_inr', 0):.0f} ({stats.get('sales_count', 0)} sales)\n\n"
        f"{summary_lines}"
    )

    sent = await send_telegram_alert(brief)
    await send_team_message("manager_agent", "founder", "autopilot_brief", summary_lines)
    await log_agent_event("manager_agent", f"[Autopilot] Founder Action Brief ready (Telegram sent={sent})", level="success")
    await set_agent_state("manager_agent", AgentStatus.IDLE, "Autopilot complete — monitoring departments")
    return {"status": "ok", "telegram_sent": sent, "actions": actions_for_founder, "stats": stats}
