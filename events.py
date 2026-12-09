"""WebSocket ConnectionManager and shared agent state/log broadcasting helpers."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

from database import db_manager, serialize_doc
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.events")

DEFAULT_AGENTS: list[dict[str, Any]] = [
    {
        "agent_id": "pain_point_hunter",
        "name": "Aria",
        "role": "Pain-Point Hunter",
        "zone": "Research Desk",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Monitoring r/SaaS, r/Entrepreneur & r/smallbusiness",
    },
    {
        "agent_id": "marketplace_map",
        "name": "Leo",
        "role": "Marketplace Mapper",
        "zone": "Strategy Desk",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Ready to map complaints to RapidAPI / Chrome / Shopify",
    },
    {
        "agent_id": "product_spec_agent",
        "name": "Nova",
        "role": "Product Spec Architect",
        "zone": "Blueprint Desk",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Ready to draft weekend MVP blueprints",
    },
    {
        "agent_id": "gig_market_radar",
        "name": "Zane",
        "role": "Gig & Market Radar",
        "zone": "Quick-Cash Desk",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Scanning micro-gigs & market signals",
    },
    {
        "agent_id": "revenue_monitor",
        "name": "Maya",
        "role": "Revenue & Uptime Ops",
        "zone": "Revenue Terminal",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Watching live product URLs & sale webhooks",
    },
    {
        "agent_id": "manager_agent",
        "name": "Atlas",
        "role": "ROI Manager",
        "zone": "Central Meeting Table",
        "status": AgentStatus.IDLE.value,
        "paused": False,
        "current_task": "Filtering scams & scoring 0-10 ROI",
    },
]


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, event_type: str, payload: Any) -> None:
        message = {"type": event_type, "payload": payload}
        stale: list[WebSocket] = []
        for ws in list(self.active_connections):
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)


ws_manager = ConnectionManager()


async def seed_default_agents() -> None:
    assert db_manager.db is not None
    now = datetime.now(timezone.utc)
    for agent in DEFAULT_AGENTS:
        existing = await db_manager.db.agent_states.find_one({"agent_id": agent["agent_id"]})
        if not existing:
            doc = dict(agent)
            doc["last_active"] = now
            await db_manager.db.agent_states.insert_one(doc)


async def is_agent_paused(agent_id: str) -> bool:
    assert db_manager.db is not None
    doc = await db_manager.db.agent_states.find_one({"agent_id": agent_id})
    return bool(doc and doc.get("paused", False))


async def set_agent_state(agent_id: str, status: AgentStatus, current_task: str) -> dict[str, Any]:
    assert db_manager.db is not None
    now = datetime.now(timezone.utc)
    existing = await db_manager.db.agent_states.find_one({"agent_id": agent_id})
    paused = bool(existing.get("paused", False)) if existing else False
    effective_status = AgentStatus.LOUNGE.value if paused else status.value

    await db_manager.db.agent_states.update_one(
        {"agent_id": agent_id},
        {
            "$set": {
                "status": effective_status,
                "current_task": current_task if not paused else "Relaxing in Coffee Lounge (Paused)",
                "last_active": now,
            }
        },
        upsert=True,
    )
    updated = await db_manager.db.agent_states.find_one({"agent_id": agent_id})
    serialized = serialize_doc(updated) or {"agent_id": agent_id, "status": effective_status, "current_task": current_task}
    await ws_manager.broadcast("agent_state", serialized)
    return serialized


async def log_agent_event(
    agent_id: str,
    message: str,
    level: str = "info",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    assert db_manager.db is not None
    doc = {
        "agent_id": agent_id,
        "level": level,
        "message": message,
        "metadata": metadata or {},
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.agent_logs.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    assert serialized is not None
    await ws_manager.broadcast("agent_log", serialized)
    return serialized


async def send_team_message(
    from_agent: str,
    to_agent: str,
    topic: str,
    content: str,
    mission_id: str | None = None,
) -> dict[str, Any]:
    assert db_manager.db is not None
    doc = {
        "from_agent": from_agent,
        "to_agent": to_agent,
        "topic": topic,
        "content": content,
        "mission_id": mission_id,
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.team_messages.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    assert serialized is not None
    await ws_manager.broadcast("team_message", serialized)
    return serialized


async def get_active_mission() -> dict[str, Any] | None:
    assert db_manager.db is not None
    missions = await db_manager.db.missions.find({"status": "active"}).sort("created_at", -1).limit(1).to_list(length=1)
    return serialize_doc(missions[0]) if missions else None
