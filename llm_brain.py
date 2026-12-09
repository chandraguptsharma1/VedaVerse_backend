"""Gemini API (`google-genai`) structured JSON scorer, scam filter, and MVP spec writer + mock fallback."""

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

    async def evaluate_pain_point(self, raw_title: str, raw_body: str, source: str) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return self._mock_evaluate(raw_title, raw_body, source)

        prompt = f"""You are the Manager AI of a Zero-Dependency Autonomous Product Studio.
Evaluate this user complaint / post from {source} and decide if it can be turned into a
"Build Once, Sell Automatically" digital product on a built-in-traffic marketplace
(RapidAPI, Chrome Web Store, Shopify App Store, Gumroad, or Notion Marketplace).

Reject (is_valid_zero_dependency=false) if it is:
- A scam, spam, get-rich-quick scheme, or trading signal pitch
- High-touch consulting/agency work or requires 24/7 human customer support
- Hardware or heavy ops/logistics

Post Title: {raw_title}
Post Details: {raw_body[:1200]}
"""
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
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

        prompt = f"""You are a Principal Product Architect.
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
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=GeneratedSpecSchema,
                    temperature=0.4,
                ),
            )
            return json.loads(response.text)
        except Exception as exc:
            logger.warning("Gemini generate_mvp_spec failed (%s); using mock fallback.", exc)
            return self._mock_spec(opportunity)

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
                "Sunday PM: Submit to marketplace review & add health URL to Virtual AI Office uptime monitor.",
            ],
            "seo_listing_title": f"{short_name} — Automated {marketplace} Tool (Zero Setup)",
            "seo_listing_description": (
                f"Stop wasting hours manually handling {short_name.lower()}. "
                f"Built specifically for founders and operators who want instant, reliable results without bloated SaaS subscriptions. "
                f"Install in 10 seconds, run with 1 click, and save 5+ hours every week."
            ),
        }


llm_brain = LLMBrain()
