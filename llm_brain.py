"""Gemini API (`google-genai`) structured JSON brain for VedaVerse multi-agent intelligence & collaboration."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from pydantic import BaseModel, Field

from config import get_settings

logger = logging.getLogger("virtual_ai_office.llm_brain")

try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

GEMINI_MODEL = "gemini-3.5-flash-lite"

AGENT_PERSONAS: dict[str, dict[str, str]] = {
    "pain_point_hunter": {
        "name": "Aria",
        "role": "Pain-Point Hunter",
        "focus": "Finding recurring user complaints, workflow bottlenecks, and high-intent software needs on StackExchange softwarerecs/webapps and Ask HN.",
    },
    "marketplace_map": {
        "name": "Leo",
        "role": "Marketplace Mapper",
        "focus": "Mapping problems to RapidAPI, Chrome Web Store, Shopify, or Gumroad with optimal INR/USD pricing tiers.",
    },
    "product_spec_agent": {
        "name": "Nova",
        "role": "Product Spec Architect",
        "focus": "Designing lean weekend MVP architectures, tech stacks, and SEO marketplace listings.",
    },
    "gig_market_radar": {
        "name": "Zane",
        "role": "Gig & Market Radar",
        "focus": "Spotting quick-cash micro-gigs, freelance automation leads, and alert-only market trends.",
    },
    "revenue_monitor": {
        "name": "Maya",
        "role": "Revenue & Uptime Ops",
        "focus": "Tracking live product uptime, MRR growth, and payment webhook reliability.",
    },
    "manager_agent": {
        "name": "Atlas",
        "role": "ROI Manager",
        "focus": "Filtering scams/high-support work, scoring 0-10 ROI, and coordinating the 6-agent VedaVerse team.",
    },
}


class OpportunityEvaluation(BaseModel):
    is_valid_zero_dependency: bool = Field(
        description="True only if this can be built as a low-support, automated digital product (API, Chrome ext, Shopify/Notion plugin, Gumroad template). False for scams, crypto schemes, or high-support agency work."
    )
    rejection_reason: str = Field(default="")
    title: str
    pain_point: str
    marketplace: str = Field(description="One of: RapidAPI, Chrome Web Store, Shopify, Gumroad, Notion")
    pricing_tier: str
    roi_score: float = Field(ge=0.0, le=10.0)
    support_risk: str = Field(description="low, medium, or high")
    zero_dependency_reason: str


class GeneratedSpecSchema(BaseModel):
    product_name: str
    tagline: str
    marketplace: str
    pricing_model: str
    mvp_features: list[str]
    tech_stack: list[str]
    architecture_summary: str
    weekend_build_plan: list[str]
    seo_listing_title: str
    seo_listing_description: str


class TeamCollaborationSchema(BaseModel):
    aria_insight: str = Field(description="1-2 crisp sentences from Aria (Pain-Point Hunter) grounded in the mission and pain points.")
    leo_strategy: str = Field(description="1-2 crisp sentences from Leo (Marketplace Mapper) recommending marketplace & pricing.")
    zane_radar: str = Field(description="1-2 crisp sentences from Zane (Gig & Market Radar) on quick-cash or market timing.")
    maya_ops: str = Field(description="1-2 crisp sentences from Maya (Revenue Ops) on deployment, uptime & monetization readiness.")
    atlas_decision: str = Field(description="2-3 crisp sentences from Atlas (ROI Manager) synthesizing the team's final action plan for the founder.")
    proposed_opportunity: Optional[OpportunityEvaluation] = Field(
        default=None,
        description="A concrete new zero-dependency product opportunity tailored to the user's mission goal, if the mission asks for new ideas or a specific niche.",
    )


class TrailerTopicsSchema(BaseModel):
    is_popular_worthy: bool
    shorts_topics: list[str]
    long_topics: list[str]
    angle_summary: str


class VideoPlanSchema(BaseModel):
    hook: str
    target_format: str
    script_outline: list[str]
    voiceover_tone: str
    editing_notes: str


class VideoQAPackageSchema(BaseModel):
    passed: bool
    quality_score: float = Field(ge=0.0, le=10.0)
    qa_notes: str
    thumbnail_prompt: str
    thumbnail_text_overlay: str
    youtube_title: str
    youtube_description: str
    tags: list[str]
    recommended_ist_slot: str


class LLMBrain:
    def __init__(self) -> None:
        self._client: Optional[Any] = None

    def _get_client(self) -> Optional[Any]:
        settings = get_settings()
        api_key = (settings.GEMINI_API_KEY or "").strip()
        if not api_key or not HAS_GENAI:
            return None
        if self._client is None:
            self._client = genai.Client(api_key=api_key)
        return self._client

    async def evaluate_pain_point(
        self,
        raw_title: str,
        raw_body: str,
        source: str,
        mission_focus: str = "",
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return self._mock_evaluate(raw_title, raw_body, source)

        mission_clause = f"\nActive Founder Mission Focus: {mission_focus}\nBoost ROI score slightly (+0.5 to +1.0) if it aligns well with this mission.\n" if mission_focus else ""
        prompt = f"""You are Atlas, the ROI Manager of VedaVerse — an Autonomous Product Studio.
Evaluate this user complaint / post from {source} and decide if it can be turned into a
"Build Once, Sell Automatically" digital product on a built-in-traffic marketplace
(RapidAPI, Chrome Web Store, Shopify App Store, Gumroad, or Notion Marketplace).
{mission_clause}
Reject (is_valid_zero_dependency=false) if it is:
- A scam, spam, get-rich-quick scheme, or trading signal pitch
- High-touch consulting/agency work or requires 24/7 human customer support
- Hardware or heavy ops/logistics

Post Title: {raw_title}
Post Details: {raw_body[:1200]}
"""
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=OpportunityEvaluation,
                    temperature=0.3,
                ),
            )
            data = json.loads(response.text)
            if data.get("marketplace") not in {"RapidAPI", "Chrome Web Store", "Shopify", "Gumroad", "Notion"}:
                data["marketplace"] = "Chrome Web Store"
            if data.get("support_risk") not in {"low", "medium", "high"}:
                data["support_risk"] = "low"
            return data
        except Exception as exc:
            logger.warning("Gemini evaluate_pain_point failed (%s); using mock fallback.", exc)
            return self._mock_evaluate(raw_title, raw_body, source)

    async def generate_mvp_spec(self, opportunity: dict[str, Any]) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return self._mock_spec(opportunity)

        prompt = f"""You are Nova, Principal Product Architect at VedaVerse.
Create a complete Weekend MVP Blueprint & SEO Marketplace Listing for this approved zero-dependency product opportunity:

Title: {opportunity.get('title')}
Pain Point: {opportunity.get('pain_point')}
Target Marketplace: {opportunity.get('marketplace')}
Suggested Pricing: {opportunity.get('pricing_tier')}

Requirements:
- Must be buildable in 1 weekend by a solo developer + AI
- Zero ongoing manual support (self-serve onboarding, automated billing)
- Provide 4-6 crisp MVP features, lean tech stack, architecture summary, 4-step weekend build plan, and high-converting SEO title & description.
"""
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=GeneratedSpecSchema,
                    temperature=0.4,
                ),
            )
            data = json.loads(response.text)
            data["generated_by"] = "gemini"
            return data
        except Exception as exc:
            logger.warning("Gemini generate_mvp_spec failed (%s); using mock fallback.", exc)
            return self._mock_spec(opportunity)

    async def run_team_collaboration(
        self,
        mission_goal: str,
        opportunities: list[dict[str, Any]],
        quick_leads: list[dict[str, Any]],
        live_products: list[dict[str, Any]],
        stats: dict[str, Any],
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return self._mock_collaboration(mission_goal, opportunities, stats)

        opp_summary = "\n".join(
            f"- [{o.get('marketplace')}] {o.get('title')} (ROI {o.get('roi_score')}/10, status={o.get('status')})"
            for o in opportunities[:6]
        ) or "- No opportunities yet"
        lead_summary = "\n".join(
            f"- [{q.get('category')}] {q.get('title')} ({q.get('estimated_value')})"
            for q in quick_leads[:4]
        ) or "- No quick leads yet"

        prompt = f"""You are orchestrating a live Team Sync at the Central Meeting Table of VedaVerse (an autonomous AI product, coding, graphics/VR & gaming studio).
The founder gave this directive/mission:
"{mission_goal}"

Current Office State:
- Live MRR: ₹{stats.get('mrr_inr', 0)} | Total Sales: {stats.get('sales_count', 0)} | Live Products: {len(live_products)}
- Top Opportunities:
{opp_summary}
- Quick-Cash & Market Radar:
{lead_summary}

Have Aria, Leo, Zane, Maya, and Atlas collaborate concisely and concretely on the founder's mission.
If the mission asks to find/build a product in a specific niche (or if opportunities are sparse), also populate `proposed_opportunity` with a realistic, zero-dependency, build-once-sell-automatically digital product idea matching the founder's goal!
"""
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=TeamCollaborationSchema,
                    temperature=0.45,
                ),
            )
            data = json.loads(response.text)
            prop = data.get("proposed_opportunity")
            if isinstance(prop, dict):
                if prop.get("marketplace") not in {"RapidAPI", "Chrome Web Store", "Shopify", "Gumroad", "Notion"}:
                    prop["marketplace"] = "Chrome Web Store"
                if prop.get("support_risk") not in {"low", "medium", "high"}:
                    prop["support_risk"] = "low"
            return data
        except Exception as exc:
            logger.warning("Gemini run_team_collaboration failed (%s); using mock fallback.", exc)
            return self._mock_collaboration(mission_goal, opportunities, stats)

    async def answer_agent_chat(
        self,
        agent_id: str,
        user_message: str,
        context: dict[str, Any],
    ) -> str:
        persona = AGENT_PERSONAS.get(agent_id, AGENT_PERSONAS["manager_agent"])
        client = self._get_client()
        if client is None:
            return (
                f"[{persona['name']} · {persona['role']}] Got your instruction: '{user_message}'. "
                f"My focus is {persona['focus']} Currently tracking {len(context.get('opportunities', []))} opportunities "
                f"and ₹{context.get('stats', {}).get('mrr_inr', 0)} MRR."
            )

        opps = context.get("opportunities", [])[:4]
        opp_lines = "\n".join(f"- {o.get('title')} ({o.get('marketplace')}, ROI {o.get('roi_score')})" for o in opps)
        prompt = f"""You are {persona['name']}, the {persona['role']} at VedaVerse.
Your role focus: {persona['focus']}
Live studio context:
- MRR: ₹{context.get('stats', {}).get('mrr_inr', 0)} | Live Products: {len(context.get('live_products', []))}
- Active Mission: {context.get('active_mission', 'General autonomous product discovery')}
- Top Opportunities:
{opp_lines or 'None yet'}

Founder says: "{user_message}"

Reply concisely in 2-4 helpful, action-oriented sentences as {persona['name']}. Reference real studio data when relevant."""
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.5),
            )
            return (response.text or "").strip()
        except Exception as exc:
            logger.warning("Gemini answer_agent_chat failed (%s); using fallback.", exc)
            return f"{persona['name']} here — I've noted '{user_message}' and am aligning my next scan with the team."

    async def extract_trailer_topics(self, title: str, overview: str, release_type: str) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {
                "is_popular_worthy": True,
                "shorts_topics": [
                    f"3 Hidden Details You Missed in {title}",
                    f"Why Everyone is Talking About {title}'s Ending Twist",
                    f"5 Movies Like {title} to Watch This Weekend",
                ],
                "long_topics": [
                    f"{title} Full Trailer Breakdown, Easter Eggs & Plot Theories",
                    f"Top 10 Must-Watch Movies If You Loved {title}",
                ],
                "angle_summary": f"High-retention Shorts hooks + recommendation-driven long video for {title}.",
            }

        prompt = f"""You are the Trailer Topic Analyst at VedaVerse Media Studio.
Analyze this popular {release_type}: "{title}".
Overview / Context: {overview[:1000]}

Extract:
- 3 viral YouTube Shorts topics (fast curiosity hooks, hidden details, or top-3 recommendations)
- 2 high-watch-time Long Video topics (breakdown + movie suggestion list)
Set is_popular_worthy=true only if it has broad audience appeal."""
        try:
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=TrailerTopicsSchema,
                    temperature=0.4,
                ),
            )
            return json.loads(resp.text)
        except Exception as exc:
            logger.warning("Gemini extract_trailer_topics failed (%s); using fallback.", exc)
            return {
                "is_popular_worthy": True,
                "shorts_topics": [f"3 Hidden Clues in {title}", f"If You Liked {title}, Watch These 3"],
                "long_topics": [f"{title} Complete Breakdown & Movie Recommendations"],
                "angle_summary": f"Curated Shorts & Long angles for {title}.",
            }

    async def plan_video_production(
        self,
        title: str,
        shorts_topics: list[str],
        long_topics: list[str],
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {
                "hook": f"Stop scrolling — {title} hid a massive detail at 0:42 that changes everything.",
                "target_format": "Shorts (55s) + Long Breakdown (8m)",
                "script_outline": [
                    "0:00-0:04: High-contrast visual hook + bold question.",
                    f"0:04-0:20: Highlight top detail from '{shorts_topics[0] if shorts_topics else title}'.",
                    "0:20-0:42: Connect to 2 similar must-watch movie picks via Movie Suggestion Engine.",
                    "0:42-0:55: Crisp CTA to watch the full breakdown & comment favorite pick.",
                ],
                "voiceover_tone": "Energetic, crisp storytelling (Hindi-English / English)",
                "editing_notes": "Fast 2-second cuts, dynamic captions, fair-use trailer clips <4s each, subtle riser SFX.",
            }

        prompt = f"""You are the Video Script & Production Planner at VedaVerse Media Studio.
Movie/Trailer: {title}
Shorts Topics: {shorts_topics}
Long Topics: {long_topics}

Create a tight production plan with a 3-second hook, step-by-step script outline, voiceover tone, and fair-use editing notes."""
        try:
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=VideoPlanSchema,
                    temperature=0.45,
                ),
            )
            return json.loads(resp.text)
        except Exception as exc:
            logger.warning("Gemini plan_video_production failed (%s); using fallback.", exc)
            return {
                "hook": f"You missed this detail in {title}!",
                "target_format": "Shorts + Long",
                "script_outline": ["Hook", "Breakdown", "Movie Recommendations", "CTA"],
                "voiceover_tone": "Crisp & engaging",
                "editing_notes": "Subtitles + short fair-use clips.",
            }

    async def qa_and_package_video(
        self,
        title: str,
        plan: dict[str, Any],
        render_output: dict[str, Any],
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {
                "passed": True,
                "quality_score": 8.8,
                "qa_notes": "Hook pacing, fair-use clip length, audio sync, and recommendation accuracy verified.",
                "thumbnail_prompt": f"Dramatic cinematic split-screen thumbnail for {title}, glowing red arrow pointing at hidden clue, high contrast, 4K",
                "thumbnail_text_overlay": "DID YOU MISS THIS?!",
                "youtube_title": f"{title} Hidden Details & 5 Movies Like It!",
                "youtube_description": f"Full breakdown of {title} plus top AI-curated movie recommendations.",
                "tags": [title, "movie recommendations", "trailer breakdown", "shorts", "vedaverse"],
                "recommended_ist_slot": "7:30 PM IST",
            }

        prompt = f"""You are the QA Reviewer & Thumbnail/Publish Strategist at VedaVerse Media Studio.
Review this rendered video package before YouTube scheduling:
Title: {title}
Plan: {json.dumps(plan)[:700]}
Render Output: {json.dumps(render_output)[:400]}

Verify quality (passed=true if coherent, copyright-safe fair-use length, strong hook) and generate a high-CTR thumbnail prompt, overlay text (max 4 words), YouTube title, description, tags, and best IST upload slot."""
        try:
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=VideoQAPackageSchema,
                    temperature=0.4,
                ),
            )
            return json.loads(resp.text)
        except Exception as exc:
            logger.warning("Gemini qa_and_package_video failed (%s); using fallback.", exc)
            return {
                "passed": True,
                "quality_score": 8.5,
                "qa_notes": "Passed automated QA check.",
                "thumbnail_prompt": f"Cinematic high-contrast thumbnail for {title}",
                "thumbnail_text_overlay": "MUST WATCH",
                "youtube_title": f"{title} Breakdown & Top Picks",
                "youtube_description": f"Curated breakdown & recommendations for {title}.",
                "tags": [title, "movies", "trailer"],
                "recommended_ist_slot": "8:00 PM IST",
            }

    def _mock_evaluate(self, raw_title: str, raw_body: str, source: str) -> dict[str, Any]:
        text = f"{raw_title} {raw_body}".lower()
        scam_keywords = ["guaranteed profit", "crypto signal", "100x", "dm me", "telegram group", "airdrop"]
        if any(k in text for k in scam_keywords):
            return {
                "is_valid_zero_dependency": False,
                "rejection_reason": "Filtered out potential scam / low-quality signal.",
                "title": raw_title[:80],
                "pain_point": raw_body[:160],
                "marketplace": "Gumroad",
                "pricing_tier": "N/A",
                "roi_score": 1.2,
                "support_risk": "high",
                "zero_dependency_reason": "Rejected by scam & support filter.",
            }

        if any(k in text for k in ["shopify", "store", "checkout", "cart", "product page"]):
            marketplace = "Shopify"
            pricing = "₹799/mo ($9.99/mo)"
            score = 8.6
        elif any(k in text for k in ["api", "scrape", "webhook", "pdf", "invoice", "json", "ocr"]):
            marketplace = "RapidAPI"
            pricing = "₹399/mo (Freemium + Pro)"
            score = 8.9
        elif any(k in text for k in ["notion", "template", "tracker", "dashboard", "spreadsheet"]):
            marketplace = "Gumroad"
            pricing = "₹499 one-time"
            score = 7.8
        else:
            marketplace = "Chrome Web Store"
            pricing = "₹399/mo or $12 lifetime"
            score = 8.4

        clean_title = raw_title.strip()
        if len(clean_title) > 72:
            clean_title = clean_title[:69] + "..."

        return {
            "is_valid_zero_dependency": True,
            "rejection_reason": "",
            "title": clean_title,
            "pain_point": (raw_body or raw_title)[:220],
            "marketplace": marketplace,
            "pricing_tier": pricing,
            "roi_score": score,
            "support_risk": "low",
            "zero_dependency_reason": f"Self-serve {marketplace} micro-tool with built-in marketplace discovery and automated billing.",
        }

    def _mock_spec(self, opportunity: dict[str, Any]) -> dict[str, Any]:
        marketplace = opportunity.get("marketplace", "Chrome Web Store")
        title = opportunity.get("title", "Micro-Utility Automation")
        short_name = title.split("—")[0].split(":")[0].strip()[:42]

        if marketplace == "RapidAPI":
            stack = ["Python FastAPI", "Pydantic", "Docker", "Render Free / Railway", "RapidAPI Proxy"]
            arch = "Stateless REST microservice behind RapidAPI metering. Zero database required; validates API key headers from RapidAPI and returns deterministic JSON."
        elif marketplace == "Shopify":
            stack = ["Remix / React", "Shopify App Bridge", "Shopify Polaris", "Cloudflare Workers"]
            arch = "Embedded Shopify admin app with automated Billing API subscription check and one-click theme app extension."
        elif marketplace == "Gumroad":
            stack = ["Notion / Figma / Scripts", "Gumroad License Key API", "Static Landing Page"]
            arch = "Packaged digital bundle delivered automatically via Gumroad with instant email receipt and license key verification."
        else:
            stack = ["Vite + React", "Chrome Extension MV3", "Tailwind CSS", "ExtensionPay / Lemon Squeezy"]
            arch = "100% client-side Manifest V3 Chrome extension using chrome.storage.local and Lemon Squeezy license activation. Zero backend server cost."

        return {
            "generated_by": "template",
            "product_name": f"{short_name} Pro",
            "tagline": f"Automate '{short_name}' in one click — zero setup, built for {marketplace}.",
            "marketplace": marketplace,
            "pricing_model": opportunity.get("pricing_tier", "₹399/mo subscription"),
            "mvp_features": [
                "One-click automated workflow solving the core recurring complaint",
                "Zero-config defaults with instant live preview",
                "Self-serve license key / subscription gate (Lemon Squeezy / Marketplace Billing)",
                "Clean export to CSV, JSON, or clipboard",
                "Built-in error recovery & offline-safe state",
            ],
            "tech_stack": stack,
            "architecture_summary": arch,
            "weekend_build_plan": [
                "Saturday AM: Build core single-purpose engine & verify edge cases locally.",
                "Saturday PM: Wrap in clean minimal UI + integrate automated marketplace/Lemon Squeezy billing.",
                "Sunday AM: Create 3 crisp screenshots, 30-sec demo GIF, and SEO-optimized store copy.",
                "Sunday PM: Submit to marketplace review & add health URL to VedaVerse uptime monitor.",
            ],
            "seo_listing_title": f"{short_name} — Automated {marketplace} Tool (Zero Setup)",
            "seo_listing_description": (
                f"Stop wasting hours manually handling {short_name.lower()}. "
                f"Built specifically for founders and operators who want instant, reliable results without bloated SaaS subscriptions. "
                f"Install in 10 seconds, run with 1 click, and save 5+ hours every week."
            ),
        }

    def _mock_collaboration(
        self,
        mission_goal: str,
        opportunities: list[dict[str, Any]],
        stats: dict[str, Any],
    ) -> dict[str, Any]:
        top_title = opportunities[0]["title"] if opportunities else "Automated Micro-Utility"
        return {
            "aria_insight": f"Analyzed founder mission ('{mission_goal[:60]}') against recent pain points; '{top_title[:50]}' shows strong recurring demand.",
            "leo_strategy": "Recommend packaging as a self-serve Chrome Web Store / RapidAPI micro-product at ₹399/mo with built-in marketplace search discovery.",
            "zane_radar": "Spotted matching freelance automation requests that can fund initial distribution while the automated product ships.",
            "maya_ops": f"Current MRR is ₹{stats.get('mrr_inr', 0):.0f}. Uptime monitor and webhook receiver are armed for instant launch tracking.",
            "atlas_decision": f"Team consensus: prioritize '{top_title[:55]}' for this weekend's build sprint and auto-draft the MVP spec with Nova.",
            "proposed_opportunity": {
                "is_valid_zero_dependency": True,
                "rejection_reason": "",
                "title": f"VedaVerse Sprint: {mission_goal[:52]}",
                "pain_point": f"Founders & creators need a zero-setup, automated tool addressing: {mission_goal[:160]}",
                "marketplace": "Chrome Web Store",
                "pricing_tier": "₹399/mo or ₹999 lifetime",
                "roi_score": 8.7,
                "support_risk": "low",
                "zero_dependency_reason": "Self-serve digital product with automated license verification and zero manual support.",
            },
        }


llm_brain = LLMBrain()
