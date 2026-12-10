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
    sw_url = (settings.MOVIE_SOFTWARE_URL or "").strip().rstrip("/")
    items: list[dict[str, Any]] = []

    if sw_url:
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                r = await client.get(
                    f"{sw_url}/api/suggestions/discover",
                    params={"sort_by": "popularity.desc", "page": 1},
                )
                if r.status_code == 200:
                    for m in r.json().get("results", [])[:8]:
                        pop = float(m.get("vote_average") or 7.5)
                        if pop < 6.0 and not m.get("overview"):
                            continue
                        items.append(
                            {
                                "tmdb_id": m.get("tmdb_id"),
                                "title": m.get("title") or "Trending Movie",
                                "year": m.get("year") or "",
                                "poster_url": m.get("poster_url"),
                                "backdrop_url": m.get("backdrop_url"),
                                "release_type": "movie_release",
                                "popularity_score": min(10.0, round(pop if pop > 0 else 7.8, 1)),
                                "trailer_url": f"https://www.themoviedb.org/movie/{m.get('tmdb_id')}" if m.get("tmdb_id") else "",
                                "source": "movie_suggestion_api",
                                "overview": m.get("overview", ""),
                            }
                        )
        except Exception as exc:
            logger.warning("Movie software discover fetch failed: %s", exc)

    if not items and tmdb_key:
        for base in ("https://api.tmdb.org/3", "https://api.themoviedb.org/3"):
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    r = await client.get(
                        f"{base}/trending/movie/day",
                        params={"api_key": tmdb_key},
                    )
                    if r.status_code == 200:
                        for m in r.json().get("results", [])[:8]:
                            pop = float(m.get("vote_average") or 7.5)
                            if pop < 6.0:
                                continue
                            poster = m.get("poster_path")
                            backdrop = m.get("backdrop_path")
                            items.append(
                                {
                                    "tmdb_id": m.get("id"),
                                    "title": m.get("title") or m.get("original_title") or "Trending Movie",
                                    "year": (m.get("release_date") or "")[:4],
                                    "poster_url": f"https://image.tmdb.org/t/p/w500{poster}" if poster else None,
                                    "backdrop_url": f"https://image.tmdb.org/t/p/original{backdrop}" if backdrop else None,
                                    "release_type": "movie_release",
                                    "popularity_score": min(10.0, round(pop, 1)),
                                    "trailer_url": f"https://www.themoviedb.org/movie/{m.get('id')}",
                                    "source": "tmdb_trending",
                                    "overview": m.get("overview", ""),
                                }
                            )
                        if items:
                            break
            except Exception as exc:
                logger.warning("TMDB trending fetch failed (%s): %s", base, exc)

    if not items:
        items = random.sample(FALLBACK_POPULAR_RELEASES, k=min(2, len(FALLBACK_POPULAR_RELEASES)))

    # Keep popular/notable releases first
    return [i for i in items if float(i.get("popularity_score", 0)) >= 6.0][:2]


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
            "movie_meta": {
                "tmdb_id": item.get("tmdb_id"),
                "year": item.get("year", ""),
                "overview": item.get("overview", ""),
                "poster_url": item.get("poster_url"),
                "backdrop_url": item.get("backdrop_url"),
                "vote_average": float(item.get("popularity_score", 7.5)),
            },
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

    meta = job.get("movie_meta") or {}
    render_output: dict[str, Any] = {
        "mode": "queued_dry_run",
        "message": "MOVIE_SOFTWARE_URL not set yet — generated ready-to-render payload for your software.",
        "software_payload": {
            "movie_title": job["title"],
            "tmdb_id": meta.get("tmdb_id"),
            "year": meta.get("year"),
            "overview": meta.get("overview") or (job.get("video_plan") or {}).get("overview", ""),
            "poster_url": meta.get("poster_url"),
            "backdrop_url": meta.get("backdrop_url"),
            "vote_average": job.get("popularity_score"),
            "trailer_url": job.get("trailer_url"),
            "shorts_topics": job.get("shorts_topics", []),
            "long_topics": job.get("long_topics", []),
            "script_outline": (job.get("video_plan") or {}).get("script_outline", []),
        },
    }

    if sw_url:
        headers = {"Authorization": f"Bearer {sw_key}"} if sw_key else {}
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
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


async def fetch_latest_movies(
    sort_by: str = "primary_release_date.desc",
    query: str = "",
    year: Optional[int] = None,
) -> dict[str, Any]:
    """Fetch latest movies from the connected Movie Suggestion API (with TMDB fallback)."""
    settings = get_settings()
    sw_url = (settings.MOVIE_SOFTWARE_URL or "").strip().rstrip("/")
    tmdb_key = (settings.TMDB_API_KEY or "").strip()

    if sw_url:
        try:
            params: dict[str, Any] = {"sort_by": sort_by, "page": 1}
            if query.strip():
                params["query"] = query.strip()
            if year:
                params["year"] = year
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(f"{sw_url}/api/suggestions/discover", params=params)
                if r.status_code == 200:
                    data = r.json()
                    return {"source": "movie_suggestion_api", "movie_software_url": sw_url, **data}
        except Exception as exc:
            logger.warning("Movie Suggestion discover failed (%s); falling back to direct TMDB.", exc)

    if tmdb_key:
        for base in ("https://api.tmdb.org/3", "https://api.themoviedb.org/3"):
            try:
                endpoint = "search/movie" if query.strip() else "discover/movie"
                params = {"api_key": tmdb_key, "language": "en-US", "include_adult": False, "page": 1}
                if query.strip():
                    params["query"] = query.strip()
                else:
                    params["sort_by"] = sort_by
                if year:
                    params["primary_release_year"] = year
                async with httpx.AsyncClient(timeout=12.0) as client:
                    r = await client.get(f"{base}/{endpoint}", params=params)
                    if r.status_code == 200:
                        raw = r.json()
                        results = []
                        for m in raw.get("results", []):
                            if m.get("adult"):
                                continue
                            poster = m.get("poster_path")
                            backdrop = m.get("backdrop_path")
                            results.append(
                                {
                                    "tmdb_id": m.get("id"),
                                    "title": m.get("title") or m.get("original_title") or "",
                                    "year": (m.get("release_date") or "")[:4],
                                    "overview": m.get("overview") or "",
                                    "poster_url": f"https://image.tmdb.org/t/p/w500{poster}" if poster else None,
                                    "backdrop_url": f"https://image.tmdb.org/t/p/original{backdrop}" if backdrop else None,
                                    "vote_average": round(float(m.get("vote_average") or 0.0), 1),
                                    "media_type": "movie",
                                }
                            )
                        return {"source": "tmdb_direct", "results": results}
            except Exception as exc:
                logger.warning("Direct TMDB discover failed (%s): %s", base, exc)

    return {"source": "fallback", "results": []}


async def create_topic_and_shorts_from_movie(movie: dict[str, Any]) -> dict[str, Any]:
    """Create a MediaJob from a movie, generate topics + script, and dispatch Shorts rendering."""
    assert db_manager.db is not None
    title = (movie.get("title") or "Untitled Movie").strip()
    tmdb_id = movie.get("tmdb_id")
    trailer_url = (
        movie.get("trailer_url")
        or (f"https://www.themoviedb.org/movie/{tmdb_id}" if tmdb_id else f"movie://{title.lower().replace(' ', '-')}")
    )
    pop_score = min(10.0, round(float(movie.get("vote_average") or 7.8) or 7.8, 1))
    overview = (movie.get("overview") or f"Latest movie release: {title}").strip()

    doc = {
        "title": title,
        "release_type": "movie_release",
        "popularity_score": pop_score,
        "trailer_url": trailer_url,
        "source": movie.get("source") or "movie_suggestion_api",
        "movie_meta": {
            "tmdb_id": tmdb_id,
            "year": movie.get("year") or "",
            "overview": overview,
            "poster_url": movie.get("poster_url"),
            "backdrop_url": movie.get("backdrop_url"),
            "vote_average": pop_score,
        },
        "stage": MediaStage.SCOUTED.value,
        "assigned_agent": "trailer_analyst",
        "shorts_topics": [],
        "long_topics": [],
        "video_plan": {"overview": overview},
        "render_output": {},
        "qa_report": {},
        "thumbnail_prompt": "",
        "publish_metadata": {},
        "scheduled_at_ist": "",
        "created_at": datetime.now(timezone.utc),
    }

    # Reuse existing job if same trailer_url exists, or insert fresh
    existing = await db_manager.db.media_jobs.find_one({"trailer_url": trailer_url})
    if existing:
        job = serialize_doc(existing)
    else:
        res = await db_manager.db.media_jobs.insert_one(doc)
        doc["_id"] = res.inserted_id
        job = serialize_doc(doc)
        assert job is not None
        await ws_manager.broadcast("media_job_created", job)

    assert job is not None
    if job.get("stage") == MediaStage.SCOUTED.value:
        job = await run_trailer_analyst(job)
    if job.get("stage") == MediaStage.TOPICS_EXTRACTED.value:
        job = await run_video_planner(job)
    if job.get("stage") == MediaStage.PLANNED.value:
        job = await run_software_operator(job)
    if job.get("stage") in {MediaStage.PRODUCING.value, MediaStage.QA_REVIEW.value}:
        job = await run_video_qa_and_scheduler(job)
    return job


async def fetch_movie_studio_projects(limit: int = 10) -> dict[str, Any]:
    """Fetch recent projects and queue status from the connected Movie Suggestion Software."""
    settings = get_settings()
    sw_url = (settings.MOVIE_SOFTWARE_URL or "").strip().rstrip("/")
    if not sw_url:
        return {"connected": False, "projects": [], "queue": []}

    projects: list[dict[str, Any]] = []
    queue: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            p_resp, q_resp = await asyncio.gather(
                client.get(f"{sw_url}/api/projects", params={"limit": limit}),
                client.get(f"{sw_url}/api/processing-queue"),
                return_exceptions=True,
            )
            if not isinstance(p_resp, Exception) and p_resp.status_code == 200:
                projects = p_resp.json()
            if not isinstance(q_resp, Exception) and q_resp.status_code == 200:
                queue = q_resp.json()
        return {"connected": True, "movie_software_url": sw_url, "projects": projects, "queue": queue}
    except Exception as exc:
        return {"connected": False, "error": str(exc), "projects": [], "queue": []}
