"""Pydantic schemas for API requests, responses, and LLM extraction."""

from __future__ import annotations

import hashlib
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

EventType = Literal["exam", "hw", "quiz", "project", "lecture", "other"]
Confidence = Literal["high", "medium", "low"]
ReviewStatus = Literal["approved", "needs_review", "dismissed"]

COURSE_COLOR_PALETTE = [
    "#166534",  # dark green
    "#0891b2",  # cyan
    "#2563eb",  # blue
    "#d97706",  # amber
    "#e11d48",  # rose
    "#0f766e",  # teal
    "#475569",  # slate
    "#db2777",  # pink
]


def compute_event_fingerprint(
    course_id: int,
    title: str,
    due_date: str,
    event_type: str,
) -> str:
    """Create a stable fingerprint for deduplicating scraped events."""
    normalized_title = re.sub(r"\s+", " ", title.strip().lower())
    normalized_title = re.sub(r"[^a-z0-9 ]", "", normalized_title)
    raw = f"{course_id}|{event_type.lower()}|{due_date.strip()}|{normalized_title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


# ---------------------------------------------------------------------------
# Course schemas
# ---------------------------------------------------------------------------

class CourseCreate(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)
    name: str = Field(..., min_length=1, max_length=120)
    professor: str = Field(default="", max_length=120)
    color: str = Field(default="#4f46e5", pattern=r"^#[0-9a-fA-F]{6}$")
    term: str = Field(default="Current Term", max_length=64)

    @field_validator("code", "name", "professor", "term", mode="before")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value


class CourseUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    professor: str | None = Field(default=None, max_length=120)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    term: str | None = Field(default=None, max_length=64)


class SourceOut(BaseModel):
    id: int
    course_id: int
    source_type: Literal["url", "pdf", "manual"]
    url: str | None = None
    filename: str | None = None
    content_hash: str | None = None
    last_fetched_at: str | None = None
    last_status: str = "pending"
    last_error: str | None = None
    event_count: int = 0


class CourseOut(BaseModel):
    id: int
    code: str
    name: str
    professor: str
    color: str
    term: str
    created_at: str
    event_count: int = 0
    upcoming_count: int = 0
    sources: list[SourceOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Event schemas
# ---------------------------------------------------------------------------

class ExtractedEvent(BaseModel):
    """Schema returned by the LLM extraction step."""

    title: str = Field(..., min_length=1, max_length=200)
    event_type: EventType = "other"
    due_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    due_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    location: str | None = Field(default=None, max_length=160)
    weight: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=500)
    confidence: Confidence = "medium"

    @field_validator("due_time", mode="before")
    @classmethod
    def clean_time(cls, value: str | None) -> str | None:
        if not value or not isinstance(value, str):
            return None
        value = value.strip()
        return value if re.match(r"^\d{2}:\d{2}$", value) else None

    @field_validator("end_date", mode="before")
    @classmethod
    def clean_end_date(cls, value: str | None) -> str | None:
        if not value or not isinstance(value, str):
            return None
        value = value.strip()
        return value if re.match(r"^\d{4}-\d{2}-\d{2}$", value) else None

    @field_validator("source_url", mode="before")
    @classmethod
    def clean_source_url(cls, value: str | None) -> str | None:
        if not value or not isinstance(value, str):
            return None
        value = value.strip()
        # Unwrap Markdown links produced by web chats, e.g. "[https://a](https://a)"
        md_match = re.match(r"^\[[^\]]*\]\((https?://[^)\s]+)\)$", value)
        if md_match:
            return md_match.group(1)
        return value[:500]


class ExtractionBatch(BaseModel):
    course_code_hint: str | None = None
    course_name_hint: str | None = None
    professor_hint: str | None = None
    events: list[ExtractedEvent] = Field(default_factory=list)


class EventCreate(BaseModel):
    course_id: int
    title: str = Field(..., min_length=1, max_length=200)
    event_type: EventType = "other"
    due_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    due_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    location: str | None = Field(default=None, max_length=160)
    weight: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=500)
    confidence: Confidence = "high"
    review_status: ReviewStatus = "approved"


class EventUpdate(BaseModel):
    course_id: int | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    event_type: EventType | None = None
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    due_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    location: str | None = Field(default=None, max_length=160)
    weight: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=500)
    confidence: Confidence | None = None
    review_status: ReviewStatus | None = None

    @field_validator("due_time", "end_date", "location", "weight", "description", "source_url", mode="before")
    @classmethod
    def empty_str_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        return value

    @field_validator("title", mode="before")
    @classmethod
    def strip_title(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value


class EventOut(BaseModel):
    id: int
    course_id: int
    source_id: int | None = None
    course_code: str
    course_name: str
    course_color: str
    professor: str
    title: str
    event_type: EventType
    due_date: str
    due_time: str | None = None
    end_date: str | None = None
    location: str | None = None
    weight: str | None = None
    description: str | None = None
    source_url: str | None = None
    confidence: Confidence
    review_status: ReviewStatus
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Ingestion & status schemas
# ---------------------------------------------------------------------------

class UrlIngestRequest(BaseModel):
    course_id: int | None = None
    course_code: str | None = Field(default=None, max_length=32)
    course_name: str | None = Field(default=None, max_length=120)
    professor: str = Field(default="", max_length=120)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    term: str = Field(default="Current Term", max_length=64)
    urls: list[str] = Field(..., min_length=1, max_length=10)
    follow_links: bool = True
    max_linked_pages: int = Field(default=6, ge=0, le=12)


class IngestResponse(BaseModel):
    course: CourseOut
    pages_fetched: int
    pdfs_parsed: int
    events_added: int
    events_skipped_duplicate: int
    discovered_urls: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    llm_provider_used: str | None = None


class BatchUrlIngestRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=12)
    term: str = Field(default="Current Term", max_length=64)
    follow_links: bool = True
    max_linked_pages: int = Field(default=4, ge=0, le=12)


class BatchUrlItemResult(BaseModel):
    url: str
    ok: bool
    course: CourseOut | None = None
    pages_fetched: int = 0
    pdfs_parsed: int = 0
    events_added: int = 0
    events_skipped_duplicate: int = 0
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class BatchUrlIngestResponse(BaseModel):
    courses_created: int
    succeeded: int
    failed: int
    total_events_added: int
    results: list[BatchUrlItemResult] = Field(default_factory=list)


class EventChangeOut(BaseModel):
    id: int
    event_id: int
    course_id: int
    course_code: str
    course_color: str
    event_title: str
    event_type: EventType
    field_name: str
    old_value: str | None = None
    new_value: str | None = None
    detected_at: str


class CourseRecheckResult(BaseModel):
    course_id: int
    course_code: str
    sources_checked: int
    sources_unchanged: int
    sources_changed: int
    events_added: int
    events_updated: int
    changes_detected: int
    warnings: list[str] = Field(default_factory=list)


class RecheckAllResponse(BaseModel):
    courses_checked: int
    total_sources_checked: int
    total_sources_unchanged: int
    total_sources_changed: int
    total_events_added: int
    total_events_updated: int
    total_changes_detected: int
    results: list[CourseRecheckResult] = Field(default_factory=list)


class PromptBuildRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=10)
    follow_links: bool = True
    max_linked_pages: int = Field(default=6, ge=0, le=12)
    course_code: str | None = Field(default=None, max_length=32)
    course_name: str | None = Field(default=None, max_length=120)


class PromptBuildResponse(BaseModel):
    prompt: str
    pages_fetched: int
    pdfs_parsed: int
    discovered_urls: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    char_count: int


class JsonIngestRequest(BaseModel):
    course_id: int | None = None
    course_code: str | None = Field(default=None, max_length=32)
    course_name: str | None = Field(default=None, max_length=120)
    professor: str = Field(default="", max_length=120)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    term: str = Field(default="Current Term", max_length=64)
    source_urls: list[str] = Field(default_factory=list)
    raw_json: str = Field(..., min_length=2)


class LlmTestResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    message: str


class StatelessSourceItem(BaseModel):
    source_type: Literal["url", "pdf", "manual"]
    url: str | None = None
    filename: str | None = None
    content_hash: str | None = None
    last_status: str = "ok"


class StatelessIngestResponse(BaseModel):
    course_code_hint: str | None = None
    course_name_hint: str | None = None
    professor_hint: str | None = None
    sources: list[StatelessSourceItem] = Field(default_factory=list)
    events: list[ExtractedEvent] = Field(default_factory=list)
    pages_fetched: int = 0
    pdfs_parsed: int = 0
    discovered_urls: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    llm_provider_used: str | None = None


class StatelessBatchItemResult(BaseModel):
    url: str
    ok: bool
    result: StatelessIngestResponse | None = None
    error: str | None = None


class StatelessBatchResponse(BaseModel):
    succeeded: int
    failed: int
    results: list[StatelessBatchItemResult] = Field(default_factory=list)


class StatelessRecheckSource(BaseModel):
    url: str
    content_hash: str | None = None


class StatelessRecheckRequest(BaseModel):
    course_code: str | None = None
    course_name: str | None = None
    sources: list[StatelessRecheckSource] = Field(..., min_length=1, max_length=12)
    force: bool = False


class StatelessRecheckResponse(BaseModel):
    sources_checked: int
    sources_unchanged: int
    sources_changed: int
    updated_sources: list[StatelessSourceItem] = Field(default_factory=list)
    events: list[ExtractedEvent] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StatelessExportEvent(BaseModel):
    id: int = 0
    fingerprint: str | None = None
    course_code: str
    course_name: str
    professor: str = ""
    title: str
    event_type: EventType = "other"
    due_date: str
    due_time: str | None = None
    end_date: str | None = None
    location: str | None = None
    weight: str | None = None
    description: str | None = None
    source_url: str | None = None


class StatelessIcsExportRequest(BaseModel):
    calendar_name: str = "Schedule Sync"
    filename: str = "schedule-sync.ics"
    events: list[StatelessExportEvent] = Field(default_factory=list)


class IcsUrlImportRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=1000)
    term: str = Field(default="Current Term", max_length=64)
    tz_offset_minutes: int | None = Field(default=None, ge=-840, le=840)
    skip_lectures: bool = False


class ImportedCourseGroup(BaseModel):
    course_code: str
    course_name: str
    events: list[ExtractedEvent] = Field(default_factory=list)


class IcsImportPreviewResponse(BaseModel):
    source_url: str | None = None
    filename: str | None = None
    content_hash: str
    total_events: int
    skipped_events: int
    courses: list[ImportedCourseGroup] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IcsImportResponse(BaseModel):
    courses_created: int
    courses_updated: int
    events_added: int
    events_skipped_duplicate: int
    skipped_routine: int = 0
    courses: list[CourseOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StatusResponse(BaseModel):
    storage_mode: Literal["sqlite", "browser"] = "sqlite"
    llm_configured: bool
    llm_provider: str | None = None
    llm_model: str | None = None
    total_courses: int
    total_events: int
    upcoming_exams: int
    due_this_week: int
    needs_review_count: int = 0
    recent_changes_count: int = 0
    auto_recheck_hours: float = 0.0
