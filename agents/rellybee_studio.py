"""RellyBee Creative Studio: 13-stage modular movie content workflow (strictly separated from VedaVerse MRR)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId

from config import get_settings
from database import db_manager, serialize_doc
from events import ws_manager

RELLYBEE_STAGES: list[tuple[str, str]] = [
    ("movie_research", "ivy"),
    ("idea_generation", "ivy"),
    ("director_approval", "rex"),
    ("scriptwriting", "luna"),
    ("voiceover", "luna"),
    ("visual_assets", "pixel"),
    ("video_editing", "kai"),
    ("rendering", "kai"),
    ("screening_review", "rex"),
    ("copyright_check", "buzz"),
    ("human_approval", "buzz"),
    ("publishing", "buzz"),
    ("analytics", "buzz"),
]

DEFAULT_RB_AGENTS: list[dict[str, Any]] = [
    {"agent_id": "rex", "name": "Rex", "role": "Creative Director", "zone": "Director & Research", "status": "idle", "paused": False, "current_task": "Reviewing studio slate"},
    {"agent_id": "ivy", "name": "Ivy", "role": "Movie Researcher", "zone": "Director & Research", "status": "idle", "paused": False, "current_task": "Tracking licensed/public film topics"},
    {"agent_id": "luna", "name": "Luna", "role": "Scriptwriter", "zone": "Scriptwriting Area", "status": "idle", "paused": False, "current_task": "Ready to draft storyboards & VO"},
    {"agent_id": "kai", "name": "Kai", "role": "Video Editor", "zone": "Video Editing Station", "status": "idle", "paused": False, "current_task": "CutLab timeline standing by"},
    {"agent_id": "pixel", "name": "Pixel", "role": "Visual Designer", "zone": "Visual Design Station", "status": "idle", "paused": False, "current_task": "Thumbnail & key art ready"},
    {"agent_id": "buzz", "name": "Buzz", "role": "Channel Manager", "zone": "Screening & Publishing", "status": "idle", "paused": False, "current_task": "Awaiting human publish approval"},
]


def _id_q(pid: str) -> dict[str, Any]:
    return {"_id": ObjectId(pid)} if ObjectId.is_valid(pid) else {"_id": pid}


async def seed_rellybee_agents() -> None:
    assert db_manager.db is not None
    now = datetime.now(timezone.utc)
    for ag in DEFAULT_RB_AGENTS:
        existing = await db_manager.db.rellybee_agents.find_one({"agent_id": ag["agent_id"]})
        if not existing:
            doc = dict(ag)
            doc["last_active"] = now
            await db_manager.db.rellybee_agents.insert_one(doc)


async def get_rellybee_state() -> dict[str, Any]:
    assert db_manager.db is not None
    agents = await db_manager.db.rellybee_agents.find().to_list(length=12)
    projects = await db_manager.db.rellybee_projects.find().sort("created_at", -1).limit(20).to_list(length=20)
    yt_connected = bool((get_settings().YOUTUBE_WEBHOOK_URL or "").strip())
    return {
        "studio": "RellyBee Creative Studio",
        "mode": "live_channel" if yt_connected else "development_demo",
        "channel_connected": yt_connected,
        "agents": [serialize_doc(a) for a in agents],
        "projects": [serialize_doc(p) for p in projects],
        "stages": [s for s, _ in RELLYBEE_STAGES],
    }


async def create_rellybee_project(title: str, format_type: str = "Shorts + Long", notes: str = "") -> dict[str, Any]:
    assert db_manager.db is not None
    doc = {
        "title": title.strip(),
        "format_type": format_type,
        "notes": notes.strip(),
        "stage": "movie_research",
        "assigned_agent": "ivy",
        "human_approved": False,
        "mode": "development_demo",
        "copyright_note": "Original commentary / licensed assets only (no unauthorized downloads).",
        "created_at": datetime.now(timezone.utc),
    }
    res = await db_manager.db.rellybee_projects.insert_one(doc)
    doc["_id"] = res.inserted_id
    serialized = serialize_doc(doc)
    assert serialized is not None
    await _set_rb_agent_status("ivy", "researching", f"Researching '{doc['title'][:36]}'")
    await ws_manager.broadcast("rellybee_project_created", serialized)
    return serialized


async def advance_rellybee_project(project_id: str) -> Optional[dict[str, Any]]:
    assert db_manager.db is not None
    proj = serialize_doc(await db_manager.db.rellybee_projects.find_one(_id_q(project_id)))
    if not proj:
        return None

    stage_names = [s for s, _ in RELLYBEE_STAGES]
    cur = proj.get("stage", "movie_research")
    if cur == "human_approval" and not proj.get("human_approved", False):
        # Explicit human authorization required before publishing
        return proj

    idx = stage_names.index(cur) if cur in stage_names else 0
    if idx >= len(RELLYBEE_STAGES) - 1:
        return proj

    next_stage, next_agent = RELLYBEE_STAGES[idx + 1]
    if next_stage in {"voiceover", "visual_assets", "video_editing", "rendering", "analytics"}:
        # A status click is not proof that production or publication happened.
        return {**proj, "blocked_reason": "This production step needs a connected worker and artifact evidence; manual advancement disabled."}
    await db_manager.db.rellybee_projects.update_one(
        _id_q(project_id),
        {"$set": {"stage": next_stage, "assigned_agent": next_agent}},
    )
    updated = serialize_doc(await db_manager.db.rellybee_projects.find_one(_id_q(project_id)))
    assert updated is not None
    await _set_rb_agent_status(next_agent, next_stage, f"{next_stage.replace('_', ' ').title()}: {updated['title'][:32]}")
    await ws_manager.broadcast("rellybee_project_updated", updated)
    return updated


async def approve_rellybee_project(project_id: str) -> Optional[dict[str, Any]]:
    assert db_manager.db is not None
    proj = serialize_doc(await db_manager.db.rellybee_projects.find_one(_id_q(project_id)))
    if not proj:
        return None
    yt_connected = bool((get_settings().YOUTUBE_WEBHOOK_URL or "").strip())
    next_stage = "human_approval"
    await db_manager.db.rellybee_projects.update_one(
        _id_q(project_id),
        {"$set": {"human_approved": True, "stage": next_stage, "assigned_agent": "buzz"}},
    )
    updated = serialize_doc(await db_manager.db.rellybee_projects.find_one(_id_q(project_id)))
    assert updated is not None
    await _set_rb_agent_status("buzz", "publishing", f"Authorized publish queue: {updated['title'][:32]}")
    await ws_manager.broadcast("rellybee_project_updated", updated)
    return updated


async def toggle_rellybee_agent(agent_id: str) -> Optional[dict[str, Any]]:
    assert db_manager.db is not None
    ag = await db_manager.db.rellybee_agents.find_one({"agent_id": agent_id})
    if not ag:
        return None
    paused = not bool(ag.get("paused", False))
    await db_manager.db.rellybee_agents.update_one(
        {"agent_id": agent_id},
        {"$set": {"paused": paused, "status": "break" if paused else "idle", "current_task": "On garden break" if paused else "Ready at studio desk"}},
    )
    updated = serialize_doc(await db_manager.db.rellybee_agents.find_one({"agent_id": agent_id}))
    if updated:
        await ws_manager.broadcast("rellybee_agent_state", updated)
    return updated


async def _set_rb_agent_status(agent_id: str, status: str, task: str) -> None:
    assert db_manager.db is not None
    await db_manager.db.rellybee_agents.update_one(
        {"agent_id": agent_id},
        {"$set": {"status": status, "current_task": task, "last_active": datetime.now(timezone.utc)}},
    )
    updated = serialize_doc(await db_manager.db.rellybee_agents.find_one({"agent_id": agent_id}))
    if updated:
        await ws_manager.broadcast("rellybee_agent_state", updated)
