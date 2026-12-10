"""Pain-Point Hunter Agent (Aria): collects REAL "I need a tool for X" demand signals.

Sources (all work from datacenter IPs like Render, no API key needed):
  - Stack Exchange softwarerecs: every question is literally a software request
  - Stack Exchange webapps: automation / web-app workflow problems
  - HN "Ask HN" posts with real engagement

Reddit was dropped: it returns 403 for unauthenticated requests from server IPs.
No fake/demo fallback: if every source fails, nothing is saved.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any

import httpx

from events import is_agent_paused, log_agent_event, set_agent_state
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.agents.pain_point_hunter")

USER_AGENT = "VedaVerseResearch/1.0"
LOOKBACK_DAYS = 30
MAX_ITEMS = 8  # each item costs one Gemini call in Atlas — keep it small

# (site, how many, title filter or None) — Stack Exchange allows 300 requests/day per IP without a key
SE_SITES: list[tuple[str, int, re.Pattern[str] | None]] = [
    ("softwarerecs", 6, None),  # every question is a software request
    ("webapps", 3, re.compile(r"automat|bulk|export|import|sync|script|integrat|batch|schedule", re.I)),
]
# Only Ask HN posts that are actually asking for / about a product
HN_NEED_RE = re.compile(r"\b(tool|tools|app|software|service|alternative|automate|extension|saas|is there)\b", re.I)
HN_MIN_COMMENTS = 5
HN_QUERIES = ["tool", "automate", "app for", "alternative"]


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


async def _fetch_stackexchange(client: httpx.AsyncClient) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    since = int(time.time()) - LOOKBACK_DAYS * 86400
    for site, limit, title_re in SE_SITES:
        resp = await client.get(
            "https://api.stackexchange.com/2.3/questions",
            params={
                "order": "desc",
                "sort": "creation",
                "site": site,
                "fromdate": since,
                "pagesize": 30,
                "filter": "withbody",
            },
        )
        if resp.status_code != 200:
            logger.info("StackExchange %s returned %s", site, resp.status_code)
            continue
        kept = 0
        for q in resp.json().get("items", []):
            if q.get("score", 0) < 0 or q.get("closed_date"):
                continue  # downvoted or closed = low quality
            if title_re and not title_re.search(q.get("title", "")):
                continue
            items.append(
                {
                    "title": html.unescape(q.get("title", "")),
                    "body": _strip_html(q.get("body", ""))[:800],
                    "source": f"stackexchange:{site}",
                    "source_url": q.get("link", ""),
                }
            )
            kept += 1
            if kept >= limit:
                break
    return items


async def _fetch_hn_ask(client: httpx.AsyncClient) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    since = int(time.time()) - LOOKBACK_DAYS * 86400
    for query in HN_QUERIES:
        resp = await client.get(
            "https://hn.algolia.com/api/v1/search",
            params={
                "query": query,
                "tags": "ask_hn",
                "numericFilters": f"created_at_i>{since},num_comments>={HN_MIN_COMMENTS}",
                "hitsPerPage": 10,
            },
        )
        if resp.status_code != 200:
            continue
        for hit in resp.json().get("hits", []):
            oid = hit.get("objectID")
            if not oid or oid in seen or not HN_NEED_RE.search(hit.get("title", "")):
                continue
            seen.add(oid)
            items.append(
                {
                    "title": hit.get("title", ""),
                    "body": _strip_html(hit.get("story_text") or "")[:800] or hit.get("title", ""),
                    "source": "hn:ask",
                    "source_url": f"https://news.ycombinator.com/item?id={oid}",
                }
            )
    return items[:3]


async def fetch_real_complaints() -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT}) as client:
        for name, fetcher in (("StackExchange", _fetch_stackexchange), ("HN", _fetch_hn_ask)):
            try:
                results.extend(await fetcher(client))
            except Exception as exc:
                logger.warning("%s fetch failed: %s", name, exc)
    return [r for r in results if r["title"] and r["source_url"]][:MAX_ITEMS]


async def run_pain_point_hunter() -> dict[str, Any]:
    agent_id = "pain_point_hunter"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused", "items_found": 0}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Reading software requests on StackExchange & Ask HN...")
    await log_agent_event(agent_id, "Scanning StackExchange (softwarerecs, webapps) + Ask HN for real tool requests...")

    complaints = await fetch_real_complaints()
    await asyncio.sleep(0.8)

    if not complaints:
        await log_agent_event(agent_id, "Sources unreachable this cycle — nothing saved (no fake data).", level="warning")
        await set_agent_state(agent_id, AgentStatus.IDLE, "No new requests found this cycle")
        return {"status": "ok", "items_found": 0}

    await set_agent_state(
        agent_id,
        AgentStatus.DELIVERING_REPORT,
        f"Handing {len(complaints)} real requests to Marketplace Mapper & Atlas",
    )
    await log_agent_event(
        agent_id,
        f"Captured {len(complaints)} real software requests; forwarding to Strategy Desk.",
        level="success",
    )

    from agents.marketplace_map import map_and_forward_complaints

    saved_count = await map_and_forward_complaints(complaints)
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Cycle complete ({saved_count} new opportunities)")
    return {"status": "ok", "items_found": len(complaints), "saved": saved_count}
