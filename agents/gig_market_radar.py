"""Gig Radar Agent (Zane): Pulls REAL remote dev jobs & contract gigs (RemoteOK + HN 'Who is hiring').

No fake/demo fallback: if the sources return nothing, nothing is saved.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from pymongo.errors import DuplicateKeyError

from database import db_manager, serialize_doc
from events import is_agent_paused, log_agent_event, set_agent_state, ws_manager
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.agents.gig_market_radar")

USER_AGENT = "Mozilla/5.0 (compatible; VedaVerseGigRadar/1.0)"

# Skills the founder can actually deliver — only jobs matching these are kept.
DEV_TAGS = {
    "python", "fastapi", "django", "flask", "javascript", "typescript", "react", "node",
    "nodejs", "api", "backend", "full stack", "fullstack", "frontend", "chrome extension",
    "scraping", "llm", "developer", "web developer", "software developer",
}
# Whole-word match on the job title (avoids "ai" matching "Paid").
DEV_TITLE_RE = re.compile(
    r"\b(python|django|fastapi|flask|react|node(?:\.?js)?|javascript|typescript|full[- ]?stack|"
    r"back[- ]?end|front[- ]?end|web developer|software (?:engineer|developer)|ai engineer|llm)\b",
    re.IGNORECASE,
)
HN_KEYWORDS = ("contract", "freelance", "part-time", "part time")

MAX_REMOTEOK = 6
MAX_HN = 4


def _clean_html(text: str) -> str:
    text = re.sub(r"<p>|<br\s*/?>", "\n", text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", html.unescape(text)).strip()


def _fix_mojibake(text: str) -> str:
    """RemoteOK sometimes double-encodes UTF-8 (e.g. 'â' instead of '–')."""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _open_to_india(location: str) -> bool:
    """Skip jobs restricted to other countries ('US Only', 'Canada Only', ...)."""
    loc = location.lower()
    if not loc or any(k in loc for k in ("worldwide", "anywhere", "india", "asia", "global")):
        return True
    return "only" not in loc


def _is_recent(iso_date: str, hours: int) -> bool:
    try:
        dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return False
    return datetime.now(timezone.utc) - dt < timedelta(hours=hours)


async def _fetch_remoteok(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """RemoteOK public API (attribution: every lead links back to remoteok.com)."""
    leads: list[dict[str, Any]] = []
    resp = await client.get("https://remoteok.com/api")
    if resp.status_code != 200:
        logger.info("RemoteOK returned %s", resp.status_code)
        return leads

    for job in resp.json()[1:]:  # first element is the API legal notice
        tags = {str(t).lower() for t in job.get("tags") or []}
        position = _fix_mojibake((job.get("position") or "").strip())
        if not position or not job.get("url"):
            continue
        if not _open_to_india(job.get("location") or ""):
            continue
        if not DEV_TITLE_RE.search(position) and not (tags & DEV_TAGS):
            continue

        smin, smax = int(job.get("salary_min") or 0), int(job.get("salary_max") or 0)
        value = f"${smin // 1000}k-${smax // 1000}k/yr" if smin and smax else "Salary not listed"
        location = (job.get("location") or "Worldwide").strip() or "Worldwide"
        leads.append(
            {
                "category": "remote_job",
                "title": f"{position} @ {_fix_mojibake(job.get('company') or 'Unknown')}"[:95],
                "summary": f"{location} · {', '.join(sorted(tags)[:5]) or 'remote'}",
                "source": "RemoteOK",
                "source_url": job["url"],
                "estimated_value": value,
                "urgency": "high" if _is_recent(job.get("date", ""), 24) else "medium",
                "posted_at": job.get("date"),
            }
        )
        if len(leads) >= MAX_REMOTEOK:
            break
    return leads


async def _fetch_hn_contracts(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Top-level comments from this month's 'Ask HN: Who is hiring?' that mention contract/freelance."""
    leads: list[dict[str, Any]] = []
    stories = await client.get(
        "https://hn.algolia.com/api/v1/search_by_date",
        params={"tags": "story,author_whoishiring", "hitsPerPage": 6},
    )
    if stories.status_code != 200:
        return leads
    thread = next(
        (h for h in stories.json().get("hits", []) if h.get("title", "").startswith("Ask HN: Who is hiring")),
        None,
    )
    if not thread:
        return leads
    thread_id = int(thread["objectID"])

    seen: set[str] = set()
    for kw in HN_KEYWORDS[:2]:
        resp = await client.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={"tags": f"comment,story_{thread_id}", "query": kw, "hitsPerPage": 50},
        )
        if resp.status_code != 200:
            continue
        for hit in resp.json().get("hits", []):
            if hit.get("parent_id") != thread_id or hit["objectID"] in seen:
                continue  # replies, not job posts
            text = _clean_html(hit.get("comment_text", ""))
            if not text or text.upper().startswith("SEEKING"):
                continue
            if not any(k in text.lower() for k in HN_KEYWORDS):
                continue
            first_line = text.split("\n", 1)[0]
            # Real HN job posts follow "Company | Role | Location | ..." on the first line
            if first_line.count("|") < 2 or first_line.lower().startswith("location:"):
                continue
            seen.add(hit["objectID"])
            money = re.search(r"\$\s?\d[\d,]*(?:k|K)?(?:\s?[-–]\s?\$?\s?\d[\d,]*(?:k|K)?)?(?:\s?/\s?(?:hr|hour|yr|year))?", text)
            leads.append(
                {
                    "category": "micro_gig",
                    "title": first_line[:95],
                    "summary": text[len(first_line):].strip()[:220] or first_line[:220],
                    "source": "HN Who is hiring",
                    "source_url": f"https://news.ycombinator.com/item?id={hit['objectID']}",
                    "estimated_value": money.group(0) if money else "Rate not listed",
                    "urgency": "medium",
                    "posted_at": hit.get("created_at"),
                }
            )
            if len(leads) >= MAX_HN:
                return leads
    return leads


async def _fetch_live_leads() -> list[dict[str, Any]]:
    leads: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        for name, fetcher in (("RemoteOK", _fetch_remoteok), ("HN", _fetch_hn_contracts)):
            try:
                leads.extend(await fetcher(client))
            except Exception as exc:
                logger.warning("%s fetch failed: %s", name, exc)
    return leads


async def run_gig_market_radar() -> dict[str, Any]:
    agent_id = "gig_market_radar"
    assert db_manager.db is not None

    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused", "saved": 0}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Scanning RemoteOK & HN for real paid dev work...")
    await log_agent_event(agent_id, "Scanning RemoteOK + HN 'Who is hiring' for real remote jobs & contract gigs...")

    leads = await _fetch_live_leads()
    await asyncio.sleep(0.6)
    saved = 0

    for lead in leads:
        existing = await db_manager.db.quick_leads.find_one({"source_url": lead["source_url"]})
        if existing:
            continue
        doc = dict(lead)
        doc["status"] = "new"
        doc["created_at"] = datetime.now(timezone.utc)
        try:
            res = await db_manager.db.quick_leads.insert_one(doc)
            doc["_id"] = res.inserted_id
            serialized = serialize_doc(doc)
            assert serialized is not None
            saved += 1
            await ws_manager.broadcast("quick_lead_created", serialized)
        except DuplicateKeyError:
            continue

    if not leads:
        await log_agent_event(agent_id, "Sources unreachable this cycle — no leads saved (no fake data).", level="warning")
    else:
        await log_agent_event(
            agent_id,
            f"Radar sweep complete: {saved} new real leads ({len(leads)} fetched).",
            level="success" if saved else "info",
        )
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Radar idle ({saved} new real leads)")
    return {"status": "ok", "fetched": len(leads), "saved": saved}
