"""Core Pydantic v2 data contracts for the B2B prospector."""

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Source(StrEnum):
    """Lead ingestion source."""

    PLACES = "places"
    CSV = "csv"
    ALL = "all"


class LeadStatus(StrEnum):
    """Lifecycle status of a stored lead."""

    PENDING = "PENDING"
    AUDITED = "AUDITED"
    BLOCKED = "BLOCKED"
    FILTERED = "FILTERED"
    ERROR = "ERROR"
    PURGED = "PURGED"


class Outcome(StrEnum):
    """Website probe outcome."""

    LIVE = "LIVE"
    NO_WEBSITE = "NO_WEBSITE"
    SOCIAL_ONLY = "SOCIAL_ONLY"
    UNREACHABLE = "UNREACHABLE"
    HTTP_ERROR = "HTTP_ERROR"
    BOT_BLOCKED = "BOT_BLOCKED_MANUAL_CHECK"


class CMS(StrEnum):
    """Detected CMS or site builder platform."""

    WIX = "Wix"
    SQUARESPACE = "Squarespace"
    WORDPRESS = "WordPress"
    WEBFLOW = "Webflow"
    SHOPIFY = "Shopify"
    SOCIAL = "Linktree/Social"
    CUSTOM = "Custom"


class Strict(BaseModel):
    """Base model forbidding extra fields and trimming string whitespace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LeadIn(Strict):
    """Normalized lead record prior to persistence."""

    source: Source
    niche: str
    city: str
    name: str = Field(min_length=1, max_length=300)
    place_id: str | None = None
    address: str | None = None
    phone_raw: str | None = None
    phone_e164: str | None = Field(default=None, pattern=r"^\+91[1-9]\d{9}$")
    website_url: str | None = None
    domain_key: str | None = None
    maps_uri: str | None = None
    business_status: str | None = None
    types: list[str] = Field(default_factory=list)
    rating: float | None = Field(default=None, ge=0, le=5)
    user_rating_count: int = Field(default=0, ge=0)
    category: str | None = None


class HtmlSignals(Strict):
    """Conversion and social signals extracted from site HTML."""

    has_whatsapp: bool = False
    has_clickable_phone: bool = False
    has_email: bool = False
    has_enquiry_form: bool = False
    has_mobile_viewport: bool = False
    instagram_url: str | None = None
    linkedin_url: str | None = None
    behance_or_houzz_url: str | None = None


class ProbeResult(Strict):
    """Result of probing a lead's website."""

    outcome: Outcome
    http_status: int | None = None
    final_url: str | None = None
    is_https: bool = False
    response_time_ms: int | None = None
    cms: CMS = CMS.CUSTOM
    signals: HtmlSignals = Field(default_factory=HtmlSignals)
    error: str | None = None


class PageSpeedResult(Strict):
    """Mobile PageSpeed Insights metrics."""

    mobile_perf_score: int | None = Field(default=None, ge=0, le=100)
    mobile_seo_score: int | None = Field(default=None, ge=0, le=100)
    lcp_seconds: float | None = None


class Score(Strict):
    """Deterministic 0-6 pre-score breakdown."""

    website_gap: int = Field(ge=0, le=2)
    business_activity: int = Field(ge=0, le=2)
    ability_to_pay: int = Field(ge=0, le=2)
    auto_score: int = Field(ge=0, le=6)
    findings: list[str] = Field(default_factory=list)


class RunSummary(Strict):
    """Summary counts and export paths for a pipeline run."""

    ingested: int = 0
    duplicates: int = 0
    audited: int = 0
    blocked: int = 0
    filtered: int = 0
    errors: int = 0
    places_calls: int = 0
    quota_halted: bool = False
    xlsx_path: Path | None = None
    csv_path: Path | None = None
