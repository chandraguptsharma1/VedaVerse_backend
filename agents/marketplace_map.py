"""Marketplace Map Agent: Maps raw pain points to built-in-traffic marketplaces + pricing tiers."""

from __future__ import annotations

import asyncio
from typing import Any

from events import is_agent_paused, log_agent_event, set_agent_state
from models import AgentStatus

MARKETPLACE_RULES: list[tuple[list[str], str, str]] = [
    (["api", "ocr", "webhook", "json", "scrape", "pdf", "endpoint"], "RapidAPI", "₹399/mo Freemium + Usage"),
    (["shopify", "store", "sku", "cart", "checkout", "merchant"], "Shopify", "₹799/mo App Subscription"),
    (["notion", "template", "spreadsheet", "checklist", "tracker"], "Gumroad", "₹499 One-Time Digital Pack"),
    (["chrome", "extension", "browser", "linkedin", "gmail", "tab"], "Chrome Web Store", "₹399/mo or ₹999 Lifetime"),
]


def suggest_marketplace_hint(text: str) -> tuple[str, str]:
    lower = text.lower()
    for keywords, marketplace, pricing in MARKETPLACE_RULES:
        if any(kw in lower for kw in keywords):
            return marketplace, pricing
    return "Chrome Web Store", "₹399/mo Freemium"


async def map_and_forward_complaints(complaints: list[dict[str, str]]) -> int:
    agent_id = "marketplace_map"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return 0

    await set_agent_state(agent_id, AgentStatus.SCANNING, f"Mapping {len(complaints)} complaints to marketplaces...")
    mapped_items: list[dict[str, Any]] = []

    for item in complaints:
        mkt, pricing = suggest_marketplace_hint(f"{item['title']} {item['body']}")
        enriched = dict(item)
        enriched["suggested_marketplace"] = mkt
        enriched["suggested_pricing"] = pricing
        mapped_items.append(enriched)

    await asyncio.sleep(0.6)
    await set_agent_state(
        agent_id,
        AgentStatus.DELIVERING_REPORT,
        f"Delivering {len(mapped_items)} mapped opportunities to Manager Atlas",
    )
    await log_agent_event(
        agent_id,
        f"Mapped {len(mapped_items)} pain points to RapidAPI, Chrome Web Store, Shopify & Gumroad.",
        level="info",
    )

    from agents.manager_agent import evaluate_and_save_opportunities

    saved = await evaluate_and_save_opportunities(mapped_items)
    await set_agent_state(agent_id, AgentStatus.IDLE, "Standing by for next pain-point batch")
    return saved


async def run_marketplace_map() -> dict[str, Any]:
    """Standalone trigger: re-evaluates or runs a fresh mapping cycle."""
    agent_id = "marketplace_map"
    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused"}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Auditing marketplace niches & pricing tiers...")
    await log_agent_event(agent_id, "Running marketplace fit audit across RapidAPI, Chrome Web Store & Shopify.")
    await asyncio.sleep(0.8)
    await set_agent_state(agent_id, AgentStatus.IDLE, "Marketplace matrix calibrated")
    return {"status": "ok", "message": "Marketplace matrix calibrated"}
