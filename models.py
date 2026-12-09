"""Pydantic schemas for Virtual AI Office."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AgentStatus(str, Enum):
    IDLE = "idle"
    SCANNING = "scanning"
    WRITING_SPEC = "writing_spec"
    DELIVERING_REPORT = "delivering_report"
    CELEBRATING_SALE = "celebrating_sale"
    LOUNGE = "lounge"


class Opportunity(BaseModel):
    id: Optional[str] = None
    title: str
    pain_point: str
    source: str = "reddit"
    source_url: str
    marketplace: Literal["RapidAPI", "Chrome Web Store", "Shopify", "Gumroad", "Notion"] = "Chrome Web Store"
    pricing_tier: str = "₹399/mo or $9 one-time"
    roi_score: float = Field(ge=0.0, le=10.0, default=7.5)
    support_risk: Literal["low", "medium", "high"] = "low"
    zero_dependency_reason: str = ""
    status: Literal["new", "approved", "dismissed", "spec_ready"] = "new"
    created_at: datetime = Field(default_factory=utc_now)


class ProductSpec(BaseModel):
    id: Optional[str] = None
    opportunity_id: str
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
    created_at: datetime = Field(default_factory=utc_now)


class QuickLead(BaseModel):
    id: Optional[str] = None
    category: Literal["micro_gig", "market_alert"]
    title: str
    summary: str
    source: str
    source_url: str
    estimated_value: str = ""
    urgency: Literal["low", "medium", "high"] = "medium"
    created_at: datetime = Field(default_factory=utc_now)


class LiveProduct(BaseModel):
    id: Optional[str] = None
    name: str
    marketplace: str
    health_url: str
    price_inr: float = 399.0
    status: Literal["online", "degraded", "offline", "unknown"] = "unknown"
    latency_ms: Optional[int] = None
    last_checked: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utc_now)


class LiveProductCreate(BaseModel):
    name: str
    marketplace: str = "RapidAPI"
    health_url: str
    price_inr: float = 399.0


class RevenueEvent(BaseModel):
    id: Optional[str] = None
    product_name: str
    provider: Literal["lemon_squeezy", "razorpay", "rapidapi", "simulation", "other"] = "other"
    event_type: Literal["subscription", "one_time"] = "subscription"
    amount_inr: float
    currency: str = "INR"
    customer_hint: str = "anonymous"
    created_at: datetime = Field(default_factory=utc_now)


class AgentState(BaseModel):
    agent_id: str
    name: str
    role: str
    zone: str
    status: AgentStatus = AgentStatus.IDLE
    paused: bool = False
    current_task: str = "Standing by for next cycle"
    last_active: datetime = Field(default_factory=utc_now)


class AgentLog(BaseModel):
    id: Optional[str] = None
    agent_id: str
    level: Literal["info", "success", "warning", "error"] = "info"
    message: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class OpportunityPatch(BaseModel):
    status: Literal["approved", "dismissed"]


class TeamMessage(BaseModel):
    id: Optional[str] = None
    from_agent: str
    to_agent: str = "all"
    topic: str = "sync"
    content: str
    mission_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)


class MissionDirective(BaseModel):
    id: Optional[str] = None
    goal: str
    status: Literal["active", "completed", "archived"] = "active"
    summary: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class MissionCreate(BaseModel):
    goal: str
    run_sync: bool = True


class CollaborateRequest(BaseModel):
    mission_id: Optional[str] = None
    topic: Optional[str] = None
    auto_generate_spec: bool = True


class AgentAskRequest(BaseModel):
    message: str


class MediaStage(str, Enum):
    SCOUTED = "scouted"
    TOPICS_EXTRACTED = "topics_extracted"
    PLANNED = "planned"
    PRODUCING = "producing"
    QA_REVIEW = "qa_review"
    NEEDS_REVISION = "needs_revision"
    SCHEDULED = "scheduled"


class MediaJob(BaseModel):
    id: Optional[str] = None
    title: str
    release_type: Literal["trailer", "movie_release"] = "trailer"
    popularity_score: float = Field(ge=0.0, le=10.0, default=8.5)
    trailer_url: str
    source: str = "trending_feed"
    stage: MediaStage = MediaStage.SCOUTED
    assigned_agent: str = "media_scout"
    shorts_topics: list[str] = Field(default_factory=list)
    long_topics: list[str] = Field(default_factory=list)
    video_plan: dict[str, Any] = Field(default_factory=dict)
    render_output: dict[str, Any] = Field(default_factory=dict)
    qa_report: dict[str, Any] = Field(default_factory=dict)
    thumbnail_prompt: str = ""
    publish_metadata: dict[str, Any] = Field(default_factory=dict)
    scheduled_at_ist: str = ""
    created_at: datetime = Field(default_factory=utc_now)


