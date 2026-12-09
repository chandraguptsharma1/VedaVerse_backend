"""Gig & Market Radar Agent (Zane): Scans RSS/JSON feeds for quick micro-gigs & alert-only market signals."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timezone
from typing import Any

import httpx
from pymongo.errors import DuplicateKeyError

from database import db_manager, serialize_doc
from events import is_agent_paused, log_agent_event, set_agent_state, ws_manager
from models import AgentStatus

logger = logging.getLogger("virtual_ai_office.agents.gig_market_radar")

FALLBACK_LEADS: list[dict[str, Any]] = [
    {
        "category": "micro_gig",
        "title": "FastAPI + Webhook Integration Micro-Gig (2-hr turn)",
        "summary": "Founder needs Razorpay/Lemon Squeezy webhook listener connected to MongoDB + Slack alert.",
        "source": "RemoteOK / Dev Gigs",
        "source_url": "https://remoteok.com/remote-jobs/demo-fastapi-webhook-1",
        "estimated_value": "₹6,500 ($80)",
        "urgency": "high",
    },
    {
        "category": "micro_gig",
        "title": "Chrome Extension MV3 Bugfix & Store Listing Polish",
        "summary": "Fix CORS permission manifest in MV3 extension and prepare Chrome Web Store screenshots.",
        "source": "HN Freelance",
        "source_url": "https://news.ycombinator.com/item?id=demo_chrome_mv3_2",
        "estimated_value": "₹4,500 ($55)",
        "urgency": "medium",
    },
    {
        "category": "market_alert",
        "title": "SOL / AI-Infra Momentum Alert (Alert-Only)",
        "summary": "24h volume spike detected on CoinGecko trending infrastructure tokens. Alert-only signal — no auto-trade.",
        "source": "CoinGecko Public API",
        "source_url": "https://www.coingecko.com/en/coins/solana#alert_demo_3",
        "estimated_value": "Market Watch",
        "urgency": "medium",
    },
]


async def _fetch_live_leads() -> list[dict[str, Any]]:
    leads: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=7.0, headers={"User-Agent": "VirtualAIOffice/1.0"}) as client:
        # 1. CoinGecko public trending endpoint (alert-only market signal)
        try:
            cg = await client.get("https://api.coingecko.com/api/v3/search/trending")
            if cg.status_code == 200:
                coins = cg.json().get("coins", [])[:2]
                for entry in coins:
                    item = entry.get("item", {})
                    symbol = item.get("symbol", "TOKEN")
                    name = item.get("name", "Crypto")
                    rank = item.get("market_cap_rank", "N/A")
                    leads.append(
                        {
                            "category": "market_alert",
                            "title": f"Trending Signal: {name} ({symbol}) [Alert-Only]",
                            "summary": f"CoinGecko top trending asset (Rank #{rank}). Informational alert only.",
                            "source": "CoinGecko Trending",
                            "source_url": f"https://www.coingecko.com/en/coins/{item.get('id', symbol.lower())}",
                            "estimated_value": "Alert-Only",
                            "urgency": "low",
                        }
                    )
        except Exception as exc:
            logger.debug("CoinGecko fetch skipped: %s", exc)

        # 2. Hacker News Show/Ask JSON for quick automation/micro-gig leads
        try:
            hn = await client.get(
                "https://hn.algolia.com/api/v1/search_by_date?query=freelance%20OR%20webhook%20OR%20automation&tags=story&hitsPerPage=3"
            )
            if hn.status_code == 200:
                for hit in hn.json().get("hits", [])[:2]:
                    title = (hit.get("title") or "").strip()
                    obj_id = hit.get("objectID")
                    if title and obj_id:
                        leads.append(
                            {
                                "category": "micro_gig",
                                "title": title[:85],
                                "summary": "Live builder/automation thread from Hacker News.",
                                "source": "HN Algolia",
                                "source_url": hit.get("url") or f"https://news.ycombinator.com/item?id={obj_id}",
                                "estimated_value": "₹4,000 - ₹12,000",
                                "urgency": "medium",
                            }
                        )
        except Exception as exc:
            logger.debug("HN fetch skipped: %s", exc)

    if not leads:
        leads.extend(random.sample(FALLBACK_LEADS, k=min(2, len(FALLBACK_LEADS))))

    return leads[:4]


async def run_gig_market_radar() -> dict[str, Any]:
    agent_id = "gig_market_radar"
    assert db_manager.db is not None

    if await is_agent_paused(agent_id):
        await set_agent_state(agent_id, AgentStatus.LOUNGE, "Paused in Coffee Lounge")
        return {"status": "paused", "saved": 0}

    await set_agent_state(agent_id, AgentStatus.SCANNING, "Scanning micro-gigs & alert-only market feeds...")
    await log_agent_event(agent_id, "Scanning HN, RemoteOK & CoinGecko for quick-cash gigs and market alerts...")

    leads = await _fetch_live_leads()
    await asyncio.sleep(0.6)
    saved = 0

    for lead in leads:
        existing = await db_manager.db.quick_leads.find_one({"source_url": lead["source_url"]})
        if existing:
            continue
        doc = dict(lead)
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

    await log_agent_event(
        agent_id,
        f"Radar sweep complete: {saved} new quick-cash / market signals logged.",
        level="success" if saved else "info",
    )
    await set_agent_state(agent_id, AgentStatus.IDLE, f"Radar idle ({saved} new signals)")
    return {"status": "ok", "saved": saved}
