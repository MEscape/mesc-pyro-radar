"""Pydantic-Modelle: Konfiguration, rohe Funde, KI-Ergebnisse."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

CATEGORIES = [
    "PRODUCT_NEWS", "NEW_FIREWORKS_RELEASE", "MANUFACTURER_ANNOUNCEMENT", "RETAILER_NEWS",
    "BROCHURE_OR_PROSPECTUS", "DISCOUNT_OR_OFFER", "PRODUCT_VIDEO", "YOUTUBE_TREND",
    "VIRAL_DISCUSSION", "COMMUNITY_TREND", "INDUSTRY_NEWS", "EVENT_OR_EXHIBITION",
    "REGULATORY_NEWS", "COMPETITOR_CONTENT", "CONTENT_OPPORTUNITY", "OTHER",
]
CATEGORY_LABELS_DE = {
    "PRODUCT_NEWS": "Produktnews", "NEW_FIREWORKS_RELEASE": "Neue Feuerwerks-Veröffentlichung",
    "MANUFACTURER_ANNOUNCEMENT": "Hersteller-Ankündigung", "RETAILER_NEWS": "Händler-News",
    "BROCHURE_OR_PROSPECTUS": "Prospekt/Katalog", "DISCOUNT_OR_OFFER": "Angebot/Rabatt",
    "PRODUCT_VIDEO": "Produktvideo", "YOUTUBE_TREND": "YouTube-Trend",
    "VIRAL_DISCUSSION": "Virale Diskussion", "COMMUNITY_TREND": "Community-Trend",
    "INDUSTRY_NEWS": "Branchen-News", "EVENT_OR_EXHIBITION": "Event/Messe/Vorschießen",
    "REGULATORY_NEWS": "Regulierung/Recht", "COMPETITOR_CONTENT": "Konkurrenz-Content",
    "CONTENT_OPPORTUNITY": "Content-Chance", "OTHER": "Sonstiges",
}
Confidence = Literal["confirmed", "rumor", "speculation", "advertisement", "opinion", "unclear"]
CONFIDENCE_LABELS_DE = {
    "confirmed": "bestätigt", "rumor": "Gerücht", "speculation": "Spekulation",
    "advertisement": "Werbung", "opinion": "Meinung", "unclear": "unklar",
}


class Source(BaseModel):
    id: str
    name: str
    type: str                       # forum_rss | forum_html | rss | youtube_channel | html_watch | manufacturer_site | retailer_site
    url: str = ""
    enabled: bool = True
    interval_minutes: int = 15
    priority: int = Field(3, ge=1, le=5)
    categories: list[str] = Field(default_factory=list)
    family: str | None = None       # gleiche Familie = gleiche "Quelle" für Dedup/Cross-Source
    role: str = "source"            # source | competitor | own_channel
    rss_url: str | None = None
    keywords: list[str] = Field(default_factory=list)   # quellenspezifische Zusatz-Keywords
    extraction: dict[str, Any] = Field(default_factory=dict)
    request_limits: dict[str, Any] = Field(default_factory=dict)
    verified: bool = False          # live geprüft?
    notes: str = ""
    # YouTube
    channel_id: str | None = None
    handle: str | None = None
    expected_title: str | None = None
    # Zusatzfelder (sitemap / search_rss)
    fast: bool = False               # Turbo-Lane: im Loop-Modus alle ~2 Minuten abfragen (nur für leichte, wichtige Feeds)
    seasonal: bool = True            # in der Saison (15.10.-05.01.) öfter, sonst seltener abfragen
    query: str = ""                  # search_rss: Suchanfrage, {year}/{next_year} werden ersetzt
    include_pattern: str = ""        # sitemap: Regex für URLs

    @property
    def fam(self) -> str:
        return self.family or self.id


class RawItem(BaseModel):
    source_id: str
    external_id: str
    url: str
    title: str
    text: str = ""
    author: str | None = None
    published_at: datetime | None = None
    reply_count: int | None = None
    view_count: int | None = None
    kind: str = "article"           # thread | video | article | link | page_change
    youtube_ids: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class AIItemResult(BaseModel):
    id: str
    what_happened: str = ""
    what_is_new: str = ""
    why_relevant: str = ""
    relevance: int = Field(0, ge=0, le=100)
    status: Confidence = "unclear"
    already_widely_known: bool = False
    urgency: Literal["low", "medium", "high"] = "low"
    notify: bool = False
    summary_de: str = ""
    mesc_opportunity: str = ""
    video_titles: list[str] = Field(default_factory=list)
    needs_more_info: str = ""
    time_sensitive: bool = False
    categories: list[str] = Field(default_factory=list)
    suggested_keywords: list[str] = Field(default_factory=list)
    # Video-Briefing (nur wenn angefordert)
    hook_de: str = ""
    talking_points: list[str] = Field(default_factory=list)
    verify_before_publish: list[str] = Field(default_factory=list)
    short_idea_de: str = ""
    thumbnail_text_de: str = ""

    @field_validator("relevance", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> int:
        try:
            return max(0, min(100, int(float(v))))
        except (TypeError, ValueError):
            return 0

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, v: Any) -> str:
        v = str(v or "unclear").strip().lower()
        return v if v in CONFIDENCE_LABELS_DE else "unclear"

    @field_validator("urgency", mode="before")
    @classmethod
    def _urg(cls, v: Any) -> str:
        v = str(v or "low").strip().lower()
        return v if v in ("low", "medium", "high") else "low"

    @field_validator("categories", mode="before")
    @classmethod
    def _cats(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            return []
        return [c for c in (str(x).strip().upper() for x in v) if c in CATEGORIES][:4]

    @field_validator("video_titles", "suggested_keywords", mode="before")
    @classmethod
    def _strlist(cls, v: Any) -> list[str]:
        return [str(x).strip() for x in v][:3] if isinstance(v, list) else []

    @field_validator("talking_points", "verify_before_publish", mode="before")
    @classmethod
    def _strlist5(cls, v: Any) -> list[str]:
        return [str(x).strip() for x in v][:5] if isinstance(v, list) else []


class Settings(BaseModel):
    timezone: str = "Europe/Berlin"
    http: dict[str, Any] = Field(default_factory=dict)
    scoring: dict[str, Any] = Field(default_factory=dict)
    notifications: dict[str, Any] = Field(default_factory=dict)
    ai: dict[str, Any] = Field(default_factory=dict)
    digest: dict[str, Any] = Field(default_factory=dict)
    deep_fetch: dict[str, Any] = Field(default_factory=dict)
    season: dict[str, Any] = Field(default_factory=dict)
    loop: dict[str, Any] = Field(default_factory=dict)
    youtube_api: dict[str, Any] = Field(default_factory=dict)
    watchdog: dict[str, Any] = Field(default_factory=dict)
    opportunity: dict[str, Any] = Field(default_factory=dict)
    trends: dict[str, Any] = Field(default_factory=dict)
    pdf: dict[str, Any] = Field(default_factory=dict)
    bootstrap_silent: bool = True
    retention_days: int = 60
