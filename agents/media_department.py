"""Media Department: 6 balanced AI agents turning popular trailers/movies into scheduled Shorts & Long videos."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from config import get_settings
from database import db_manager, serialize_doc
from events import log_agent_event, send_team_message, ws_manager
from llm_brain import llm_brain
from models import MediaStage
from notifier import send_telegram_alert

logger = logging.getLogger("virtual_ai_office.agents.media_department")

# Prevents overlapping cycles so no agent is ever overworked
_pipeline_lock = asyncio.Lock()

FALLBACK_POPULAR_RELEASES: list[dict[str, Any]] = [
    {
        "title": "Dune: Messiah — Official Teaser Breakdown",
        "release_type": "trailer",
        "popularity_score": 9.4,
        "trailer_url": "https://www.youtube.com/watch?v=demo_dune_messiah_trailer",
        "source": "trending_trailers",
        "overview": "Sci-fi epic continuation with massive global anticipation, desert warfare visuals, and hidden lore clues.",
    },
    {
        "title": "Spider-Man: Brand New Day — Trailer & Easter Eggs",
        "release_type": "trailer",
        "popularity_score": 9.2,
        "trailer_url": "https://www.youtube.com/watch?v=demo_spiderman_bnd_trailer",
        "source": "trending_trailers",
        "overview": "Street-level MCU reboot trailer packed with villain teases, suit details, and multiverse callbacks.",
    },
    {
        "title": "Kalki 2898 AD: Part 2 — Release Window & Lore",
        "release_type": "movie_release",
        "popularity_score": 9.1,
        "trailer_url": "https://www.youtube.com/watch?v=demo_kalki2_release",
        "source": "indian_box_office",
        "overview": "Pan-India sci-fi mythology sequel trending across India with huge fan theory demand.",
    },
]


def _id_query(job_id: str) -> dict[str, Any]:
    if ObjectId.is_valid(job_id):
        return {"_id": ObjectId(job_id)}
    return {"_id": job_id}


async def _fetch_popular_trailers() -> list[dict[str, Any]]:
    settings = get_settings()
    tmdb_key = (settings.TMDB_API_KEY or "").strip()
    items: list[dict[str, Any]] = []

    if tmdb_key:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.get(
                    "https://api.themoviedb.org/3/trending/movie/day",
                    params={"api_key": tmdb_key},
                )
                if r.status_code == 200:
                    for m in r.json().get("results", [])[:5]:
                        pop = float(m.get("vote_average", 7.5))
                        if pop < 6.8:
                            continue
                        items.append(
                            {
                                "title": m.get("title") or m.get("original_title") or "Trending Movie",
                                "release_type": "movie_release",
                                "popularity_score": min(10.0, round(pop, 1)),
                                "trailer_url": f"https://www.themoviedb.org/movie/{m.get('id')}",
                                "source": "tmdb_trending",
                                "overview": m.get("overview", ""),
                            }
                        )
        except Exception as exc:
            logger.warning("TMDB trending fetch failed: %s", exc)

    if not items:
        items = random.sample(FALLBACK_POPULAR_RELEASES, k=min(2, len(FALLBACK_POPULAR_RELEASES)))

    # Strict popularity filter: ignore low-hype noise
    return [i for i in items if float(i.get("popularity_score", 0)) >= 7.5][:2]


async def run_media_scout() -> Optional[dict[str, Any]]:
    """Agent 1: Lists only popular new trailers/releases & hands off to Trailer Analyst."""
    assert db_manager.db is not None
    candidates = await _fetch_popular_trailers()
    for item in candidates:
        existing = await db_manager.db.media_jobs.find_one({"trailer_url": item["trailer_url"]})
        if existing:
            continue
        doc = {
            "title": item["title"],
            "release_type": item["release_type"],
            "popularity_score": float(item["popularity_score"]),
            "trailer_url": item["trailer_url"],
            "source": item["source"],
            "stage": MediaStage.SCOUTED.value,
            "assigned_agent": "trailer_analyst",
            "shorts_topics": [],
            "long_topics": [],
            "video_plan": {"overview": item.get("overview", "")},
            "render_output": {},
            "qa_report": {},
            "thumbnail_prompt": "",
            "publish_metadata": {},
            "scheduled_at_ist": "",
            "created_at": datetime.now(timezone.utc),
        }
        try:
            res = await db_manager.db.media_jobs.insert_one(doc)
            doc["_id"] = res.inserted_id
            serialized = serialize_doc(doc)
            assert serialized is not None
            await ws_manager.broadcast("media_job_created", serialized)
            await send_team_message(
                "media_scout",
                "trailer_analyst",
                "media_handoff",
                f"Popular {doc['release_type']} scouted ({doc['popularity_score']}/10): {doc['title']}",
            )
            await log_agent_event("manager_agent", f"[Media Scout] Queued popular release: {doc['title']}", level="info")
            return serialized
        except DuplicateKeyError:
            continue
    return None


async def run_trailer_analyst(job: dict[str, Any]) -> dict[str, Any]:
    """Agent 2: Watches/analyzes trailer context & extracts Shorts + Long video topics."""
    assert db_manager.db is not None
    overview = (job.get("video_plan") or {}).get("overview", "")
    topics = await llm_brain.extract_trailer_topics(job["title"], overview, job.get("release_type", "trailer"))
    if not topics.get("is_popular_worthy", True):
        return job

    await db_manager.db.media_jobs.update_one(
        _id_query(job["id"]),
        {
            "$set": {
                "shorts_topics": topics.get("shorts_topics", []),
                "long_topics": topics.get("long_topics", []),
                "stage": MediaStage.TOPICS_EXTRACTED.value,
                "assigned_agent": "video_planner",
            }
        },
    )
    updated = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job["id"])))
    assert updated is not None
    await ws_manager.broadcast("media_job_updated", updated)
    await send_team_message(
        "trailer_analyst",
        "video_planner",
        "topics_ready",
        f"Extracted {len(updated['shorts_topics'])} Shorts & {len(updated['long_topics'])} Long topics for '{updated['title']}'.",
    )
    return updated


async def run_video_planner(job: dict[str, Any]) -> dict[str, Any]:
    """Agent 3: Designs the script, hook, and editing blueprint for the video."""
    assert db_manager.db is not None
    plan = await llm_brain.plan_video_production(
        job["title"],
        job.get("shorts_topics", []),
        job.get("long_topics", []),
    )
    await db_manager.db.media_jobs.update_one(
        _id_query(job["id"]),
        {
            "$set": {
                "video_plan": plan,
                "stage": MediaStage.PLANNED.value,
                "assigned_agent": "software_operator",
            }
        },
    )
    updated = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job["id"])))
    assert updated is not None
    await ws_manager.broadcast("media_job_updated", updated)
    await send_team_message(
        "video_planner",
        "software_operator",
        "plan_ready",
        f"Production plan ready for '{updated['title']}'. Passing to Movie Suggestion Software Runner.",
    )
    return updated


async def run_software_operator(job: dict[str, Any]) -> dict[str, Any]:
    """Agent 4: Runs the user's Movie Suggestion / Video Software (local or live URL), 1 job at a time."""
    assert db_manager.db is not None
    settings = get_settings()
    sw_url = (settings.MOVIE_SOFTWARE_URL or "").strip().rstrip("/")
    sw_key = (settings.MOVIE_SOFTWARE_API_KEY or "").strip()

    await db_manager.db.media_jobs.update_one(
        _id_query(job["id"]),
        {"$set": {"stage": MediaStage.PRODUCING.value, "assigned_agent": "software_operator"}},
    )

    render_output: dict[str, Any] = {
        "mode": "queued_dry_run",
        "message": "MOVIE_SOFTWARE_URL not set yet — generated ready-to-render payload for your software.",
        "software_payload": {
            "movie_title": job["title"],
            "shorts_topics": job.get("shorts_topics", []),
            "long_topics": job.get("long_topics", []),
            "script_outline": (job.get("video_plan") or {}).get("script_outline", []),
        },
    }

    if sw_url:
        headers = {"Authorization": f"Bearer {sw_key}"} if sw_key else {}
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{sw_url}/api/render",
                    headers=headers,
                    json=render_output["software_payload"],
                )
                if 200 <= resp.status_code < 300:
                    render_output = {"mode": "live_software", "status_code": resp.status_code, "response": resp.json()}
                else:
                    render_output = {"mode": "software_error", "status_code": resp.status_code, "detail": resp.text[:300]}
        except Exception as exc:
            render_output = {"mode": "software_unreachable", "detail": repr(exc)}

    await db_manager.db.media_jobs.update_one(
        _id_query(job["id"]),
        {
            "$set": {
                "render_output": render_output,
                "stage": MediaStage.QA_REVIEW.value,
                "assigned_agent": "video_qa",
            }
        },
    )
    updated = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job["id"])))
    assert updated is not None
    await ws_manager.broadcast("media_job_updated", updated)
    await send_team_message(
        "software_operator",
        "video_qa",
        "render_done",
        f"Software run finished ({render_output['mode']}) for '{updated['title']}'. Ready for QA inspection.",
    )
    return updated


async def run_video_qa_and_scheduler(job: dict[str, Any]) -> dict[str, Any]:
    """Agents 5 & 6: QA reviews the video; if passed, Thumbnail & Scheduler packages and schedules it."""
    assert db_manager.db is not None
    pkg = await llm_brain.qa_and_package_video(
        job["title"],
        job.get("video_plan", {}),
        job.get("render_output", {}),
    )
    passed = bool(pkg.get("passed", True))

    if not passed:
        await db_manager.db.media_jobs.update_one(
            _id_query(job["id"]),
            {
                "$set": {
                    "qa_report": {"passed": False, "score": pkg.get("quality_score", 5.0), "notes": pkg.get("qa_notes", "")},
                    "stage": MediaStage.NEEDS_REVISION.value,
                    "assigned_agent": "video_planner",
                }
            },
        )
        updated = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job["id"])))
        assert updated is not None
        await ws_manager.broadcast("media_job_updated", updated)
        return updated

    # QA passed -> Thumbnail & Upload Scheduler packages & schedules
    publish_meta = {
        "youtube_title": pkg.get("youtube_title", job["title"]),
        "youtube_description": pkg.get("youtube_description", ""),
        "tags": pkg.get("tags", []),
        "thumbnail_text_overlay": pkg.get("thumbnail_text_overlay", "MUST WATCH"),
    }
    yt_webhook = (get_settings().YOUTUBE_WEBHOOK_URL or "").strip()
    if yt_webhook:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(yt_webhook, json={"job_id": job["id"], **publish_meta})
        except Exception as exc:
            logger.warning("YouTube scheduler webhook skipped: %s", exc)

    await db_manager.db.media_jobs.update_one(
        _id_query(job["id"]),
        {
            "$set": {
                "qa_report": {"passed": True, "score": pkg.get("quality_score", 8.8), "notes": pkg.get("qa_notes", "")},
                "thumbnail_prompt": pkg.get("thumbnail_prompt", ""),
                "publish_metadata": publish_meta,
                "scheduled_at_ist": pkg.get("recommended_ist_slot", "7:30 PM IST"),
                "stage": MediaStage.SCHEDULED.value,
                "assigned_agent": "publish_scheduler",
            }
        },
    )
    updated = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job["id"])))
    assert updated is not None
    await ws_manager.broadcast("media_job_updated", updated)
    await send_team_message(
        "publish_scheduler",
        "all",
        "video_scheduled",
        f"QA Passed ({pkg.get('quality_score', 8.8)}/10)! Scheduled '{publish_meta['youtube_title']}' for {updated['scheduled_at_ist']}.",
    )
    await send_telegram_alert(
        f"<b>Media Studio: Video Scheduled</b>\n"
        f"Title: {publish_meta['youtube_title']}\n"
        f"QA Score: {pkg.get('quality_score', 8.8)}/10\n"
        f"Slot: {updated['scheduled_at_ist']}"
    )
    return updated


async def advance_media_job(job_id: str) -> Optional[dict[str, Any]]:
    assert db_manager.db is not None
    job = serialize_doc(await db_manager.db.media_jobs.find_one(_id_query(job_id)))
    if not job:
        return None
    stage = job.get("stage")
    if stage == MediaStage.SCOUTED.value:
        return await run_trailer_analyst(job)
    if stage == MediaStage.TOPICS_EXTRACTED.value:
        return await run_video_planner(job)
    if stage == MediaStage.PLANNED.value:
        return await run_software_operator(job)
    if stage in {MediaStage.PRODUCING.value, MediaStage.QA_REVIEW.value}:
        return await run_video_qa_and_scheduler(job)
    return job


async def run_media_department_cycle() -> dict[str, Any]:
    """Runs 1 balanced step per stage (max 1 item per stage) so no agent is overloaded."""
    if _pipeline_lock.locked():
        return {"status": "busy", "message": "Media pipeline cycle already running"}

    async with _pipeline_lock:
        assert db_manager.db is not None
        progressed: list[str] = []

        # Advance 1 job at each downstream stage first (backpressure-friendly: clear queue before adding more)
        for stage, runner in [
            (MediaStage.QA_REVIEW.value, run_video_qa_and_scheduler),
            (MediaStage.PLANNED.value, run_software_operator),
            (MediaStage.TOPICS_EXTRACTED.value, run_video_planner),
            (MediaStage.SCOUTED.value, run_trailer_analyst),
        ]:
            docs = await db_manager.db.media_jobs.find({"stage": stage}).sort("created_at", -1).limit(1).to_list(length=1)
            if docs:
                res = await runner(serialize_doc(docs[0]))
                progressed.append(f"{stage}->{res.get('stage')}")
                await asyncio.sleep(0.3)

        # Only scout a new popular trailer if active queue has < 3 unfinished jobs
        active_count = len(
            [
                j
                for j in await db_manager.db.media_jobs.find().sort("created_at", -1).limit(15).to_list(length=15)
                if j.get("stage") != MediaStage.SCHEDULED.value
            ]
        )
        new_job = None
        if active_count < 3:
            new_job = await run_media_scout()
            if new_job:
                progressed.append(f"scouted:{new_job['title'][:30]}")

        return {"status": "ok", "progressed": progressed, "active_queue": active_count}
