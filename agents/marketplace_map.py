"""Marketplace Map Agent (Leo): real demand + competition research, then marketplace + pricing.

For every NEW pain point Leo measures (free APIs, work from Render, no keys):
  - Demand:      how often the topic was discussed on Hacker News in the last 12 months
  - Competition: GitHub repos solving it + "Show HN" launches of similar products
The research is saved on the opportunity and handed to Atlas so ROI scoring uses data.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from database import db_manager
from events import is_agent_paused, log_agent_event, set_agent_state
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.agents.marketplace_map")

MARKETPLACE_RULES: list[tuple[list[str], str, str]] = [
    (["api", "ocr", "webhook", "json", "scrape", "pdf", "endpoint"], "RapidAPI", "₹399/mo Freemium + Usage"),
    (["shopify", "store", "sku", "cart", "checkout", "merchant"], "Shopify", "₹799/mo App Subscription"),
    (["notion", "template", "spreadsheet", "checklist", "tracker", "sheets"], "Gumroad", "₹499 One-Time Digital Pack"),
    (["chrome", "extension", "browser", "linkedin", "gmail", "tab", "screenshot", "youtube"], "Chrome Web Store", "₹399/mo or ₹999 Lifetime"),
]

STOPWORDS = set(
    """a an the and or of to for in on at by with from into is are was were be been can could would should
    do does did how what which who why when where there any some my our your i we you it this that these those
    software tool tools app apps program alternative alternatives best good way need looking want help
    allows allow user users solely using use free simple easy lightweight possible get make ask hn
    give will isn don doesn just like other normal anyone know know way ways""".split()
)


def suggest_marketplace_hint(text: str) -> tuple[str, str]:
    words = set(re.findall(r"[a-z]+", text.lower()))
    for keywords, marketplace, pricing in MARKETPLACE_RULES:
        if words & set(keywords):
            return marketplace, pricing
    return "Chrome Web Store", "₹399/mo Freemium"


def extract_keywords(title: str, limit: int = 3) -> str:
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9+.-]{2,}", title.lower())
    picked: list[str] = []
    for w in words:
        w = w.strip(".-")
        if w and w not in STOPWORDS and w not in picked:
            picked.append(w)
    return " ".join(picked[:limit])


def _level(value: int, medium: int, high: int) -> str:
    return "high" if value >= high else "medium" if value >= medium else "low"


async def research_market(client: httpx.AsyncClient, title: str) -> dict[str, Any]:
    """Return demand/competition numbers for one pain point. Missing numbers stay None."""
    keywords = extract_keywords(title)
    research: dict[str, Any] = {
        "keywords": keywords,
        "hn_mentions_12m": None,
        "show_hn_launches": None,
        "github_repos": None,
        "top_competitor": None,
    }
    if not keywords:
        return research

    year_ago = int(time.time()) - 365 * 86400
    try:
        r = await client.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": keywords, "numericFilters": f"created_at_i>{year_ago}", "hitsPerPage": 0},
        )
        if r.status_code == 200:
            research["hn_mentions_12m"] = int(r.json().get("nbHits", 0))
        r = await client.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": keywords, "tags": "show_hn", "hitsPerPage": 0},
        )
        if r.status_code == 200:
            research["show_hn_launches"] = int(r.json().get("nbHits", 0))
    except Exception as exc:
        logger.info("HN research failed for '%s': %s", keywords, exc)

    try:
        # Unauthenticated GitHub search: 10 requests/min — fine for <=8 new items per cycle
        r = await client.get(
            "https://api.github.com/search/repositories",
            params={"q": keywords, "sort": "stars", "per_page": 1},
            headers={"Accept": "application/vnd.github+json"},
        )
        if r.status_code == 200:
            data = r.json()
            research["github_repos"] = int(data.get("total_count", 0))
            top = (data.get("items") or [None])[0]
            if top:
                research["top_competitor"] = {
                    "name": top.get("full_name"),
                    "stars": top.get("stargazers_count", 0),
                    "url": top.get("html_url"),
                }
        else:
            logger.info("GitHub search returned %s", r.status_code)
    except Exception as exc:
        logger.info("GitHub research failed for '%s': %s", keywords, exc)

    mentions = research["hn_mentions_12m"]
    repos, launches = research["github_repos"], research["show_hn_launches"]
    if mentions is not None:
        research["demand"] = _level(mentions, medium=10, high=50)
    if repos is not None or launches is not None:
        research["competition"] = _level(max(repos or 0, (launches or 0) * 10), medium=50, high=500)
    if "demand" in research and "competition" in research:
        good = research["demand"] != "low" and research["competition"] != "high"
        research["verdict"] = "opportunity" if good else "weak"
    return research


def research_summary(r: dict[str, Any]) -> str:
    top = r.get("top_competitor") or {}
    return (
        f"Market research (real data): keywords='{r.get('keywords')}', "
        f"HN mentions last 12 months={r.get('hn_mentions_12m')}, "
        f"Show HN launches={r.get('show_hn_launches')}, GitHub repos={r.get('github_repos')}, "
        f"top competitor={top.get('name')} ({top.get('stars')} stars). "
        f"Demand={r.get('demand', 'unknown')}, competition={r.get('competition', 'unknown')}."
    )


async def map_and_forward_complaints(complaints: list[dict[str, str]]) -> int:
    agent_id = "marketplace_map"
    assert db_manager.db is not None
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return 0

    # Only research items Atlas has not already seen — saves API quota and Gemini calls
    fresh: list[dict[str, str]] = []
    for item in complaints:
        if not await db_manager.db.opportunities.find_one({"source_url": item.get("source_url", "")}):
            fresh.append(item)
    if not fresh:
        await set_agent_state(agent_id, AgentStatus.IDLE, "No new pain points to research")
        return 0

    await set_agent_state(agent_id, AgentStatus.SCANNING, f"Researching demand & competition for {len(fresh)} ideas...")
    mapped_items: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": "VedaVerseResearch/1.0"}) as client:
        for item in fresh:
            mkt, pricing = suggest_marketplace_hint(f"{item['title']} {item['body']}")
            research = await research_market(client, item["title"])
            enriched = dict(item)
            enriched["suggested_marketplace"] = mkt
            enriched["suggested_pricing"] = pricing
            enriched["market_research"] = research
            enriched["body"] = f"{item['body']}\n\n{research_summary(research)}"
            mapped_items.append(enriched)

    good = sum(1 for m in mapped_items if m["market_research"].get("verdict") == "opportunity")
    await set_agent_state(
        agent_id,
        AgentStatus.DELIVERING_REPORT,
        f"Delivering {len(mapped_items)} researched ideas ({good} look promising) to Atlas",
    )
    await log_agent_event(
        agent_id,
        f"Researched {len(mapped_items)} ideas with HN + GitHub data: {good} promising (demand up, competition not high).",
        level="success" if good else "info",
    )

    from agents.manager_agent import evaluate_and_save_opportunities

    saved = await evaluate_and_save_opportunities(mapped_items)
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Researched {len(mapped_items)} ideas · {good} promising")
    return saved


async def run_marketplace_map() -> dict[str, Any]:
    """Manual trigger ("Scan Now"): Leo has no own source, so he runs Aria's fresh scan through research."""
    agent_id = "marketplace_map"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused"}

    from agents.pain_point_hunter import fetch_real_complaints

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Pulling fresh pain points to research...")
    complaints = await fetch_real_complaints()
    saved = await map_and_forward_complaints(complaints) if complaints else 0
    return {"status": "ok", "fetched": len(complaints), "saved": saved}
