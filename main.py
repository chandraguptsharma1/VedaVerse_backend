"""FastAPI application entry point for Virtual AI Office."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from agents.gig_market_radar import run_gig_market_radar
from agents.manager_agent import run_manager_agent, run_team_meeting_sync
from agents.marketplace_map import run_marketplace_map
from agents.media_department import (
    advance_media_job,
    create_topic_and_shorts_from_movie,
    fetch_latest_movies,
    fetch_movie_studio_projects,
    run_media_department_cycle,
)
from agents.pain_point_hunter import run_pain_point_hunter
from agents.product_spec_agent import generate_spec_for_opportunity, run_product_spec_agent
from agents.revenue_monitor import check_all_live_products, compute_revenue_stats, record_revenue_event
from config import get_settings
from database import db_manager, serialize_doc
from events import get_active_mission, log_agent_event, seed_default_agents, send_team_message, set_agent_state, ws_manager
from llm_brain import llm_brain
from notifier import send_telegram_alert
from models import (
    AgentAskRequest,
    AgentStatus,
    CollaborateRequest,
    LiveProductCreate,
    MissionCreate,
    OpportunityPatch,
)
from scheduler import start_scheduler, stop_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("virtual_ai_office.main")


def _id_query(item_id: str) -> dict[str, Any]:
    if ObjectId.is_valid(item_id):
        return {"_id": ObjectId(item_id)}
    return {"_id": item_id}


async def _bootstrap_initial_data() -> None:
    """Ensure first-time users see a populated office immediately on boot."""
    assert db_manager.db is not None
    existing_opps = await db_manager.db.opportunities.find().limit(1).to_list(length=1)
    if not existing_opps:
        asyncio.create_task(run_pain_point_hunter())
        asyncio.create_task(run_gig_market_radar())


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db_manager.connect()
    await seed_default_agents()
    start_scheduler()
    await _bootstrap_initial_data()
    yield
    stop_scheduler()
    await db_manager.close()


app = FastAPI(
    title="VedaVerse — Autonomous AI Studio",
    version="1.0.0",
    lifespan=lifespan,
)

settings = get_settings()
allowed_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
if settings.FRONTEND_URL and settings.FRONTEND_URL not in allowed_origins:
    allowed_origins.append(settings.FRONTEND_URL.rstrip("/"))

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"https://.*\.netlify\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "vedaverse-ai-studio",
        "db_mode": db_manager.db_mode,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/state")
async def get_office_state() -> dict[str, Any]:
    assert db_manager.db is not None
    agents = await db_manager.db.agent_states.find().to_list(length=20)
    opportunities = await db_manager.db.opportunities.find().sort("created_at", -1).limit(20).to_list(length=20)
    specs = await db_manager.db.product_specs.find().sort("created_at", -1).limit(20).to_list(length=20)
    quick_leads = await db_manager.db.quick_leads.find().sort("created_at", -1).limit(20).to_list(length=20)
    live_products = await db_manager.db.live_products.find().sort("created_at", -1).limit(30).to_list(length=30)
    revenue_events = await db_manager.db.revenue_events.find().sort("created_at", -1).limit(25).to_list(length=25)
    logs = await db_manager.db.agent_logs.find().sort("created_at", -1).limit(35).to_list(length=35)
    team_messages = await db_manager.db.team_messages.find().sort("created_at", -1).limit(30).to_list(length=30)
    missions = await db_manager.db.missions.find().sort("created_at", -1).limit(10).to_list(length=10)
    media_jobs = await db_manager.db.media_jobs.find().sort("created_at", -1).limit(15).to_list(length=15)
    stats = await compute_revenue_stats()

    return {
        "agents": [serialize_doc(a) for a in agents],
        "opportunities": [serialize_doc(o) for o in opportunities],
        "product_specs": [serialize_doc(s) for s in specs],
        "quick_leads": [serialize_doc(q) for q in quick_leads],
        "live_products": [serialize_doc(p) for p in live_products],
        "revenue_events": [serialize_doc(r) for r in revenue_events],
        "agent_logs": [serialize_doc(l) for l in logs],
        "team_messages": [serialize_doc(m) for m in team_messages],
        "missions": [serialize_doc(m) for m in missions],
        "media_jobs": [serialize_doc(j) for j in media_jobs],
        "stats": stats,
    }


@app.post("/api/agents/{agent_id}/trigger")
async def trigger_agent(agent_id: str) -> dict[str, Any]:
    runners = {
        "pain_point_hunter": run_pain_point_hunter,
        "marketplace_map": run_marketplace_map,
        "product_spec_agent": run_product_spec_agent,
        "gig_market_radar": run_gig_market_radar,
        "revenue_monitor": check_all_live_products,
        "manager_agent": run_manager_agent,
    }
    runner = runners.get(agent_id)
    if not runner:
        raise HTTPException(status_code=404, detail=f"Unknown agent_id: {agent_id}")

    asyncio.create_task(runner())
    return {"status": "triggered", "agent_id": agent_id}


@app.post("/api/agents/{agent_id}/toggle")
async def toggle_agent(agent_id: str) -> dict[str, Any]:
    assert db_manager.db is not None
    agent = await db_manager.db.agent_states.find_one({"agent_id": agent_id})
    if not agent:
        raise HTTPException(status_code=404, detail=f"Unknown agent_id: {agent_id}")

    new_paused = not bool(agent.get("paused", False))
    await db_manager.db.agent_states.update_one(
        {"agent_id": agent_id},
        {"$set": {"paused": new_paused, "last_active": datetime.now(timezone.utc)}},
    )
    if new_paused:
        updated = await set_agent_state(agent_id, AgentStatus.LOUNGE, "Relaxing in Coffee Lounge (Paused)")
    else:
        updated = await set_agent_state(agent_id, AgentStatus.IDLE, "Resumed at workstation")
    return {"status": "ok", "agent": updated}


@app.get("/api/missions")
async def list_missions() -> dict[str, Any]:
    assert db_manager.db is not None
    missions = await db_manager.db.missions.find().sort("created_at", -1).limit(15).to_list(length=15)
    team_messages = await db_manager.db.team_messages.find().sort("created_at", -1).limit(30).to_list(length=30)
    return {
        "missions": [serialize_doc(m) for m in missions],
        "team_messages": [serialize_doc(m) for m in team_messages],
    }


@app.post("/api/missions")
async def create_mission(payload: MissionCreate) -> dict[str, Any]:
    assert db_manager.db is not None
    goal = payload.goal.strip()
    if not goal:
        raise HTTPException(status_code=400, detail="Mission goal cannot be empty")

    doc = {
        "goal": goal,
        "status": "active",
        "summary": "",
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.missions.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    assert serialized is not None

    await ws_manager.broadcast("mission_created", serialized)
    await send_team_message("founder", "all", "mission", f"New Founder Mission: {goal}", mission_id=serialized["id"])
    await log_agent_event("manager_agent", f"New mission received from Founder: '{goal[:65]}'", level="info")

    if payload.run_sync:
        asyncio.create_task(run_team_meeting_sync(mission_goal=goal, mission_id=serialized["id"]))

    return {"status": "ok", "mission": serialized}


@app.post("/api/agents/collaborate")
async def trigger_team_collaboration(payload: CollaborateRequest | None = None) -> dict[str, Any]:
    body = payload or CollaborateRequest()
    asyncio.create_task(
        run_team_meeting_sync(
            mission_goal=body.topic,
            mission_id=body.mission_id,
            auto_generate_spec=body.auto_generate_spec,
        )
    )
    return {"status": "started", "message": "Team Sync convened at Central Meeting Table"}


@app.post("/api/agents/{agent_id}/ask")
async def ask_agent(agent_id: str, body: AgentAskRequest) -> dict[str, Any]:
    assert db_manager.db is not None
    agent = await db_manager.db.agent_states.find_one({"agent_id": agent_id})
    if not agent:
        raise HTTPException(status_code=404, detail=f"Unknown agent_id: {agent_id}")

    question = body.message.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    await send_team_message("founder", agent_id, "direct", question)

    opps = [serialize_doc(o) for o in await db_manager.db.opportunities.find().sort("created_at", -1).limit(5).to_list(length=5)]
    prods = [serialize_doc(p) for p in await db_manager.db.live_products.find().limit(10).to_list(length=10)]
    active_m = await get_active_mission()
    stats = await compute_revenue_stats()

    reply = await llm_brain.answer_agent_chat(
        agent_id=agent_id,
        user_message=question,
        context={
            "opportunities": [o for o in opps if o],
            "live_products": [p for p in prods if p],
            "active_mission": active_m.get("goal") if active_m else "",
            "stats": stats,
        },
    )
    msg = await send_team_message(agent_id, "founder", "reply", reply)
    await log_agent_event(agent_id, f"Replied to Founder: {reply[:65]}", level="info")
    return {"status": "ok", "reply": reply, "message": msg}


@app.post("/api/notifications/test")
async def test_notifications() -> dict[str, Any]:
    sent = await send_telegram_alert(
        "<b>VedaVerse Studio Alert Test</b>\nYour 6 AI agents are connected and ready to send live updates!"
    )
    return {
        "status": "sent" if sent else "not_configured",
        "message": "Notification dispatched" if sent else "Set WHATSAPP_PHONE + CALLMEBOT_API_KEY (or Meta/Telegram vars) in .env",
    }


@app.get("/api/media/jobs")
async def list_media_jobs() -> dict[str, Any]:
    assert db_manager.db is not None
    jobs = await db_manager.db.media_jobs.find().sort("created_at", -1).limit(20).to_list(length=20)
    return {"media_jobs": [serialize_doc(j) for j in jobs]}


@app.post("/api/media/pipeline/run")
async def trigger_media_pipeline() -> dict[str, Any]:
    return await run_media_department_cycle()


@app.post("/api/media/jobs/{job_id}/advance")
async def advance_single_media_job(job_id: str) -> dict[str, Any]:
    updated = await advance_media_job(job_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Media job not found")
    return {"status": "ok", "job": updated}


@app.get("/api/media/movies/latest")
async def get_latest_movies(
    sort_by: str = "primary_release_date.desc",
    query: str = "",
    year: Optional[int] = None,
) -> dict[str, Any]:
    return await fetch_latest_movies(sort_by=sort_by, query=query, year=year)


@app.post("/api/media/movies/create-shorts")
async def create_shorts_from_movie(payload: dict[str, Any]) -> dict[str, Any]:
    if not (payload.get("title") or "").strip():
        raise HTTPException(status_code=400, detail="Movie title is required")
    job = await create_topic_and_shorts_from_movie(payload)
    return {"status": "ok", "job": job}


@app.get("/api/media/movies/projects")
async def get_movie_studio_projects(limit: int = 10) -> dict[str, Any]:
    return await fetch_movie_studio_projects(limit=limit)


@app.post("/api/opportunities/{opportunity_id}/generate-spec")
async def trigger_generate_spec(opportunity_id: str) -> dict[str, Any]:
    spec = await generate_spec_for_opportunity(opportunity_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return {"status": "ok", "spec": spec}


@app.patch("/api/opportunities/{opportunity_id}")
async def update_opportunity_status(opportunity_id: str, body: OpportunityPatch) -> dict[str, Any]:
    assert db_manager.db is not None
    res = await db_manager.db.opportunities.update_one(
        _id_query(opportunity_id),
        {"$set": {"status": body.status}},
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    updated = await db_manager.db.opportunities.find_one(_id_query(opportunity_id))
    serialized = serialize_doc(updated)
    await ws_manager.broadcast("opportunity_updated", serialized)
    return {"status": "ok", "opportunity": serialized}


@app.post("/api/products")
async def add_live_product(payload: LiveProductCreate) -> dict[str, Any]:
    assert db_manager.db is not None
    doc = {
        "name": payload.name.strip(),
        "marketplace": payload.marketplace,
        "health_url": payload.health_url.strip(),
        "price_inr": float(payload.price_inr),
        "status": "unknown",
        "latency_ms": None,
        "last_checked": None,
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.live_products.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    await ws_manager.broadcast("product_created", serialized)
    asyncio.create_task(check_all_live_products())
    return {"status": "ok", "product": serialized}


@app.post("/api/webhooks/revenue")
async def receive_revenue_webhook(
    request: Request,
    x_webhook_secret: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    cfg = get_settings()
    if cfg.WEBHOOK_SECRET and cfg.WEBHOOK_SECRET != "dev-webhook-secret":
        if x_webhook_secret != cfg.WEBHOOK_SECRET:
            raise HTTPException(status_code=401, detail="Invalid webhook secret")

    payload: dict[str, Any] = await request.json()

    # Normalize Lemon Squeezy, Razorpay, RapidAPI, or generic JSON payloads
    provider = "other"
    product_name = payload.get("product_name") or payload.get("name") or "AI Micro-Product"
    amount_inr = float(payload.get("amount_inr") or 399.0)
    event_type = payload.get("event_type", "subscription")
    customer_hint = payload.get("customer_hint") or "customer"

    if "meta" in payload and "event_name" in payload.get("meta", {}):
        # Lemon Squeezy format
        provider = "lemon_squeezy"
        attrs = payload.get("data", {}).get("attributes", {})
        product_name = attrs.get("product_name") or product_name
        total_cents = attrs.get("total", 499)
        amount_inr = round(float(total_cents) * 0.84, 2) if attrs.get("currency", "USD") == "USD" else float(total_cents) / 100
        customer_hint = attrs.get("user_email", "lemon-customer")
    elif "payload" in payload and "payment" in payload.get("payload", {}):
        # Razorpay format
        provider = "razorpay"
        entity = payload["payload"]["payment"].get("entity", {})
        amount_inr = float(entity.get("amount", 39900)) / 100.0
        customer_hint = entity.get("email") or entity.get("contact") or "razorpay-user"
        product_name = entity.get("description") or product_name
    elif "subscription" in payload or payload.get("source") == "rapidapi":
        provider = "rapidapi"
        product_name = payload.get("api_name") or product_name
        amount_inr = float(payload.get("amount_inr") or 399.0)

    result = await record_revenue_event(
        product_name=product_name,
        amount_inr=amount_inr,
        provider=provider,
        event_type=event_type,
        customer_hint=customer_hint,
    )
    return {"status": "recorded", **result}


@app.post("/api/webhooks/simulate-sale")
async def simulate_sale() -> dict[str, Any]:
    result = await record_revenue_event(
        product_name="LinkedIn-to-Notion Exporter Pro",
        amount_inr=399.0,
        provider="simulation",
        event_type="subscription",
        customer_hint="demo-founder@example.com",
    )
    return {"status": "simulated", **result}


@app.websocket("/ws/office")
async def office_websocket(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    try:
        while True:
            # Keep connection alive; ignore client pings
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)
