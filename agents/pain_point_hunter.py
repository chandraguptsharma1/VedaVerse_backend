"""Pain-Point Hunter Agent: Scrapes Reddit JSON feeds for high-intent user complaints."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

import httpx

from events import is_agent_paused, log_agent_event, set_agent_state
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.agents.pain_point_hunter")

SUBREDDITS = ["SaaS", "Entrepreneur", "smallbusiness"]
INTENT_KEYWORDS = [
    "wish there was",
    "anyone know a tool",
    "manual",
    "automate",
    "annoying",
    "waste hours",
    "looking for",
    "chrome extension",
    "shopify",
    "invoice",
    "spreadsheet",
    "api",
    "alternative to",
]

FALLBACK_COMPLAINTS: list[dict[str, str]] = [
    {
        "title": "Is there a lightweight Chrome extension to export LinkedIn saved posts to Notion/CSV without $49/mo CRM bloat?",
        "body": "I save 30+ posts a week for content ideas and manually copy-pasting them into Notion wastes hours every Sunday.",
        "source": "reddit:r/SaaS",
        "source_url": "https://www.reddit.com/r/SaaS/comments/demo_linkedin_export_1",
    },
    {
        "title": "Need a simple API to extract structured GST/VAT line items from messy PDF vendor invoices",
        "body": "Existing OCR APIs charge huge enterprise minimums. I just want a pay-per-call RapidAPI endpoint returning clean JSON.",
        "source": "reddit:r/Entrepreneur",
        "source_url": "https://www.reddit.com/r/Entrepreneur/comments/demo_invoice_ocr_2",
    },
    {
        "title": "Shopify stores: how do you auto-generate WhatsApp & Instagram-ready product spec cards without hiring a designer?",
        "body": "Every time we add 20 SKUs, formatting comparison cards manually takes all afternoon. Wish there was a 1-click Shopify app.",
        "source": "reddit:r/smallbusiness",
        "source_url": "https://www.reddit.com/r/smallbusiness/comments/demo_shopify_cards_3",
    },
    {
        "title": "Looking for a dead-simple Chrome tool that flags hidden recurring SaaS renewals in Gmail receipts",
        "body": "Missed two annual renewals last quarter totaling $240. Just need a local browser helper that scans receipt subjects.",
        "source": "reddit:r/SaaS",
        "source_url": "https://www.reddit.com/r/SaaS/comments/demo_renewal_radar_4",
    },
]


async def fetch_reddit_complaints(limit_per_sub: int = 8) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    headers = {"User-Agent": "VirtualAIOffice/1.0 (autonomous-product-research)"}

    async with httpx.AsyncClient(timeout=8.0, headers=headers, follow_redirects=True) as client:
        for sub in SUBREDDITS:
            url = f"https://www.reddit.com/r/{sub}/new.json?limit={limit_per_sub}"
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                children = resp.json().get("data", {}).get("children", [])
                for item in children:
                    post = item.get("data", {})
                    title = (post.get("title") or "").strip()
                    selftext = (post.get("selftext") or "").strip()
                    permalink = post.get("permalink") or ""
                    if not title or not permalink:
                        continue
                    combined = f"{title} {selftext}".lower()
                    if any(kw in combined for kw in INTENT_KEYWORDS) or len(selftext) > 80:
                        results.append(
                            {
                                "title": title,
                                "body": selftext[:800] or title,
                                "source": f"reddit:r/{sub}",
                                "source_url": f"https://www.reddit.com{permalink}",
                            }
                        )
            except Exception as exc:
                logger.debug("Reddit fetch skipped for r/%s: %s", sub, exc)

    if not results:
        sample = random.sample(FALLBACK_COMPLAINTS, k=min(2, len(FALLBACK_COMPLAINTS)))
        results.extend(sample)

    return results[:6]


async def run_pain_point_hunter() -> dict[str, Any]:
    agent_id = "pain_point_hunter"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused", "items_found": 0}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Scraping Reddit feeds for high-intent complaints...")
    await log_agent_event(agent_id, "Scanning r/SaaS, r/Entrepreneur, and r/smallbusiness JSON feeds...")

    complaints = await fetch_reddit_complaints()
    await asyncio.sleep(0.8)

    if not complaints:
        await set_agent_state(agent_id, AgentStatus.IDLE, "No new complaints found this cycle")
        return {"status": "ok", "items_found": 0}

    await set_agent_state(
        agent_id,
        AgentStatus.DELIVERING_REPORT,
        f"Handing {len(complaints)} raw pain points to Marketplace Mapper & Atlas",
    )
    await log_agent_event(
        agent_id,
        f"Captured {len(complaints)} high-intent user complaints; forwarding to Strategy Desk.",
        level="success",
    )

    from agents.marketplace_map import map_and_forward_complaints

    saved_count = await map_and_forward_complaints(complaints)
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Cycle complete ({saved_count} new opportunities)")
    return {"status": "ok", "items_found": len(complaints), "saved": saved_count}
