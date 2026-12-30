"""FastAPI backend for Schedule Sync."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.change_detector import reconcile_course_events
from app.config import Settings, get_settings
from app.database import Database
from app.demo_data import build_demo_term_payload, seed_demo_term
from app.extractor import (
    LLMExtractor,
    LLMOverride,
    UpstreamTrafficError,
    _parse_batch_safely,
    build_standalone_prompt,
)
from app.ics_export import events_to_ics, safe_ics_filename
from app.ics_import import ParsedIcsResult, fetch_and_parse_ics_url, parse_ics_content
from app.rate_limit import SlidingWindowRateLimiter
from app.schemas import (
    BatchUrlIngestRequest,
    BatchUrlIngestResponse,
    BatchUrlItemResult,
    CourseCreate,
    CourseOut,
    CourseRecheckResult,
    CourseUpdate,
    EventChangeOut,
    EventCreate,
    EventOut,
    EventUpdate,
    IcsImportPreviewResponse,
    IcsImportResponse,
    IcsUrlImportRequest,
    ImportedCourseGroup,
    IngestResponse,
    JsonIngestRequest,
    LlmTestResponse,
    PromptBuildRequest,
    PromptBuildResponse,
    RecheckAllResponse,
    StatelessBatchItemResult,
    StatelessBatchResponse,
    StatelessIcsExportRequest,
    StatelessIngestResponse,
    StatelessRecheckRequest,
    StatelessRecheckResponse,
    StatelessSourceItem,
    StatusResponse,
    UrlIngestRequest,
)
from app.scraper import (
    FetchedDocument,
    crawl_course_urls,
    extract_pdf_text,
    sha256_text,
    validate_safe_url,
)

logger = logging.getLogger("schedule_sync")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _derive_course_label_from_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    path_parts = [p for p in parsed.path.split("/") if p]
    slug = path_parts[-1] if path_parts else (parsed.hostname or "COURSE")
    slug = slug.replace(".html", "").replace(".pdf", "").replace("_", " ").replace("-", " ")
    code = slug.upper()[:16].strip() or "COURSE"
    name = slug.title()[:80].strip() or "Imported Course"
    return code, name


def _extract_llm_override(request: Request) -> LLMOverride | None:
    """Read optional BYOK LLM credentials from request headers (never stored or logged)."""
    api_key = (request.headers.get("x-llm-api-key") or "").strip()
    if not api_key:
        return None
    provider = (request.headers.get("x-llm-provider") or "gemini").strip().lower()
    if provider not in ("gemini", "openai", "anthropic"):
        raise HTTPException(status_code=400, detail=f"Unsupported X-LLM-Provider: {provider}")
    model = (request.headers.get("x-llm-model") or "").strip() or None
    fallback_raw = request.headers.get("x-llm-fallback-model")
    fallback_model = fallback_raw.strip() if fallback_raw is not None else None
    base_url = (request.headers.get("x-llm-base-url") or "").strip() or None
    if base_url:
        if provider != "openai":
            base_url = None
        else:
            try:
                base_url = validate_safe_url(base_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid LLM Base URL: {exc}") from exc
    return LLMOverride(
        provider=provider,
        api_key=api_key,
        model=model,
        fallback_model=fallback_model,
        base_url=base_url,
    )


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    is_browser_mode = app_settings.storage_mode == "browser"
    app_db = db if db is not None else Database(app_settings.resolved_db_path())
    extractor = LLMExtractor(app_settings)
    rate_limiter = SlidingWindowRateLimiter(
        max_requests=app_settings.rate_limit_per_minute,
        window_seconds=60.0,
    )

    async def run_course_recheck(
        course_id: int,
        force: bool = False,
        llm_override: LLMOverride | None = None,
    ) -> CourseRecheckResult:
        course = app_db.get_course(course_id)
        if not course:
            raise HTTPException(status_code=404, detail="Course not found.")

        saved_sources = app_db.list_recheckable_sources(course_id)
        if not saved_sources:
            return CourseRecheckResult(
                course_id=course_id,
                course_code=course["code"],
                sources_checked=0,
                sources_unchanged=0,
                sources_changed=0,
                events_added=0,
                events_updated=0,
                changes_detected=0,
                warnings=["No re-checkable URL sources saved for this course."],
            )

        urls = [s["url"] for s in saved_sources]
        source_by_url = {s["url"]: s for s in saved_sources}
        crawl = await crawl_course_urls(
            seed_urls=urls,
            follow_links=False,
            max_linked_pages=0,
            settings=app_settings,
        )

        warnings = list(crawl.warnings)
        docs_to_extract: list[FetchedDocument] = []
        source_id_by_url: dict[str, int] = {}
        sources_unchanged = 0
        sources_changed = 0

        for doc in crawl.documents:
            prev = source_by_url.get(doc.url or "")
            if prev:
                source_id_by_url[doc.url or ""] = prev["id"]
                if not force and prev.get("content_hash") == doc.content_hash:
                    app_db.update_source_fetch(prev["id"], last_status="unchanged")
                    sources_unchanged += 1
                    continue
                sources_changed += 1
                docs_to_extract.append(doc)
            else:
                # Redirected to a slightly different final URL
                sources_changed += 1
                docs_to_extract.append(doc)

        events_added = 0
        events_updated = 0
        changes_detected = 0

        if docs_to_extract:
            active_extractor = extractor.with_override(llm_override)
            try:
                batch, provider_used, ext_warnings = await active_extractor.extract(
                    documents=docs_to_extract,
                    course_code=course["code"],
                    course_name=course["name"],
                )
            except UpstreamTrafficError as exc:
                for doc in docs_to_extract:
                    prev = source_by_url.get(doc.url or "")
                    if prev:
                        app_db.update_source_fetch(prev["id"], last_status="error", last_error=str(exc)[:300])
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except (RuntimeError, ValueError) as exc:
                for doc in docs_to_extract:
                    prev = source_by_url.get(doc.url or "")
                    if prev:
                        app_db.update_source_fetch(prev["id"], last_status="error", last_error=str(exc)[:300])
                raise HTTPException(status_code=502, detail=str(exc)) from exc

            warnings.extend(ext_warnings)

            for doc in docs_to_extract:
                prev = source_by_url.get(doc.url or "")
                status_label = "updated" if provider_used else "no_llm_key"
                if prev:
                    app_db.update_source_fetch(
                        prev["id"],
                        last_status=status_label,
                        content_hash=doc.content_hash,
                        raw_excerpt=doc.content[:2000],
                    )
                else:
                    sid = app_db.record_source(
                        course_id=course_id,
                        source_type=doc.source_type,
                        url=doc.url,
                        filename=doc.filename,
                        content_hash=doc.content_hash,
                        last_status=status_label,
                        raw_excerpt=doc.content[:2000],
                    )
                    if doc.url:
                        source_id_by_url[doc.url] = sid

            if batch.events:
                default_sid = next(iter(source_id_by_url.values()), None)
                rec = reconcile_course_events(
                    db=app_db,
                    course_id=course_id,
                    extracted_events=[ev.model_dump() for ev in batch.events],
                    source_id_by_url=source_id_by_url,
                    default_source_id=default_sid,
                )
                events_added = rec.events_added
                events_updated = rec.events_updated
                changes_detected = rec.changes_detected

        return CourseRecheckResult(
            course_id=course_id,
            course_code=course["code"],
            sources_checked=len(saved_sources),
            sources_unchanged=sources_unchanged,
            sources_changed=sources_changed,
            events_added=events_added,
            events_updated=events_updated,
            changes_detected=changes_detected,
            warnings=warnings,
        )

    async def _recheck_loop(interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            for course in app_db.list_courses():
                try:
                    await run_course_recheck(course["id"], force=False)
                except Exception as exc:
                    logger.warning("Auto re-check failed for %s: %s", course["code"], exc)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        bg_task: asyncio.Task | None = None
        if not is_browser_mode and app_settings.auto_recheck_hours and app_settings.auto_recheck_hours > 0:
            interval = max(60.0, app_settings.auto_recheck_hours * 3600.0)
            bg_task = asyncio.create_task(_recheck_loop(interval))
            logger.info("Scheduled auto re-check every %.2f hour(s).", app_settings.auto_recheck_hours)
        try:
            yield
        finally:
            if bg_task:
                bg_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bg_task

    app = FastAPI(
        title="Schedule Sync",
        description="Consolidate course schedules, exams, and assignments from professor websites and syllabus PDFs.",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.state.settings = app_settings
    app.state.db = app_db
    app.state.extractor = extractor
    app.state.rate_limiter = rate_limiter

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend assets not found.")
        return FileResponse(index_path)

    @app.get("/api/health", include_in_schema=False)
    async def health_check() -> dict:
        return {"ok": True, "storage_mode": app_settings.storage_mode}

    @app.get("/api/status", response_model=StatusResponse)
    async def get_status() -> StatusResponse:
        if is_browser_mode:
            stats = {
                "total_courses": 0,
                "total_events": 0,
                "upcoming_exams": 0,
                "due_this_week": 0,
                "needs_review_count": 0,
                "recent_changes_count": 0,
            }
        else:
            stats = app_db.get_stats()
        provider = extractor.provider
        return StatusResponse(
            storage_mode=app_settings.storage_mode,
            llm_configured=provider is not None,
            llm_provider=provider,
            llm_model=extractor.model_name,
            auto_recheck_hours=0.0 if is_browser_mode else app_settings.auto_recheck_hours,
            **stats,
        )

    # ------------------------------------------------------------------
    # Courses
    # ------------------------------------------------------------------

    @app.get("/api/courses", response_model=list[CourseOut])
    async def list_courses() -> list[dict]:
        return app_db.list_courses()

    @app.post("/api/courses", response_model=CourseOut, status_code=201)
    async def create_course(payload: CourseCreate) -> dict:
        return app_db.create_course(
            code=payload.code,
            name=payload.name,
            professor=payload.professor,
            color=payload.color,
            term=payload.term,
        )

    @app.patch("/api/courses/{course_id}", response_model=CourseOut)
    async def update_course(course_id: int, payload: CourseUpdate) -> dict:
        updated = app_db.update_course(course_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Course not found.")
        return updated

    @app.delete("/api/courses/{course_id}")
    async def delete_course(course_id: int) -> dict:
        if not app_db.delete_course(course_id):
            raise HTTPException(status_code=404, detail="Course not found.")
        return {"deleted": True, "course_id": course_id}

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    @app.get("/api/events", response_model=list[EventOut])
    async def list_events(
        course_ids: str | None = Query(default=None, description="Comma-separated course IDs"),
        event_types: str | None = Query(default=None, description="Comma-separated event types"),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        search: str | None = Query(default=None),
        include_dismissed: bool = Query(default=False),
    ) -> list[dict]:
        parsed_course_ids: list[int] | None = None
        if course_ids:
            try:
                parsed_course_ids = [int(x.strip()) for x in course_ids.split(",") if x.strip()]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid course_ids parameter.") from exc

        parsed_types: list[str] | None = None
        if event_types:
            parsed_types = [x.strip() for x in event_types.split(",") if x.strip()]

        return app_db.list_events(
            course_ids=parsed_course_ids,
            event_types=parsed_types,
            start_date=start_date,
            end_date=end_date,
            search=search,
            include_dismissed=include_dismissed,
        )

    @app.post("/api/events", response_model=EventOut, status_code=201)
    async def create_event(payload: EventCreate) -> dict:
        course = app_db.get_course(payload.course_id)
        if not course:
            raise HTTPException(status_code=404, detail="Course not found.")
        source_id = app_db.record_source(
            course_id=payload.course_id,
            source_type="manual",
            last_status="ok",
        )
        added, _ = app_db.insert_events(
            course_id=payload.course_id,
            events=[payload.model_dump()],
            source_id=source_id,
        )
        if added == 0:
            raise HTTPException(status_code=409, detail="An identical event already exists for this course.")
        events = app_db.list_events(course_ids=[payload.course_id])
        # Return the newly inserted matching event
        for ev in reversed(events):
            if ev["title"] == payload.title.strip() and ev["due_date"] == payload.due_date:
                return ev
        return events[-1]

    @app.patch("/api/events/{event_id}", response_model=EventOut)
    async def update_event(event_id: int, payload: EventUpdate) -> dict:
        updates = payload.model_dump(exclude_unset=True)
        if "course_id" in updates and updates["course_id"] is not None:
            if not app_db.get_course(updates["course_id"]):
                raise HTTPException(status_code=404, detail="Target course not found.")
        try:
            updated = app_db.update_event(event_id, updates)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=409,
                detail="Another event with the same course, type, title, and date already exists.",
            ) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="Event not found.")
        return updated

    @app.post("/api/events/approve-all")
    async def approve_all_events(course_ids: str | None = Query(default=None)) -> dict:
        parsed_course_ids: list[int] | None = None
        if course_ids:
            try:
                parsed_course_ids = [int(x.strip()) for x in course_ids.split(",") if x.strip()]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid course_ids parameter.") from exc
        count = app_db.approve_all_pending(course_ids=parsed_course_ids)
        return {"approved_count": count}

    @app.delete("/api/events/{event_id}")
    async def delete_event(event_id: int) -> dict:
        if not app_db.delete_event(event_id):
            raise HTTPException(status_code=404, detail="Event not found.")
        return {"deleted": True, "event_id": event_id}

    # ------------------------------------------------------------------
    # Export: RFC 5545 .ics calendar files
    # ------------------------------------------------------------------

    @app.get("/api/export/ics")
    async def export_ics(
        course_ids: str | None = Query(default=None, description="Comma-separated course IDs"),
        event_types: str | None = Query(default=None, description="Comma-separated event types"),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        search: str | None = Query(default=None),
    ) -> Response:
        parsed_course_ids: list[int] | None = None
        if course_ids:
            try:
                parsed_course_ids = [int(x.strip()) for x in course_ids.split(",") if x.strip()]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid course_ids parameter.") from exc

        parsed_types: list[str] | None = None
        if event_types:
            parsed_types = [x.strip() for x in event_types.split(",") if x.strip()]

        events = app_db.list_events(
            course_ids=parsed_course_ids,
            event_types=parsed_types,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )

        cal_name = "Schedule Sync"
        filename = "schedule-sync.ics"
        if parsed_course_ids and len(parsed_course_ids) == 1:
            course = app_db.get_course(parsed_course_ids[0])
            if course:
                cal_name = f"{course['code']} — {course['name']}"
                filename = safe_ics_filename(course["code"])

        ics_body = events_to_ics(events, calendar_name=cal_name)
        return Response(
            content=ics_body,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/events/{event_id}/ics")
    async def export_single_event_ics(event_id: int) -> Response:
        ev = app_db.get_event(event_id)
        if not ev:
            raise HTTPException(status_code=404, detail="Event not found.")
        ics_body = events_to_ics([ev], calendar_name=f"{ev['course_code']} — {ev['title']}")
        filename = safe_ics_filename(f"{ev['course_code']}-{ev['title']}")
        return Response(
            content=ics_body,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # Ingestion: URLs (with shallow crawling + linked PDFs)
    # ------------------------------------------------------------------

    async def _ingest_urls_for_course(
        payload: UrlIngestRequest,
        active_extractor: LLMExtractor,
    ) -> IngestResponse:
        crawl = await crawl_course_urls(
            seed_urls=payload.urls,
            follow_links=payload.follow_links,
            max_linked_pages=payload.max_linked_pages,
            settings=app_settings,
        )

        warnings = list(crawl.warnings)
        try:
            batch, provider_used, ext_warnings = await active_extractor.extract(
                documents=crawl.documents,
                course_code=payload.course_code,
                course_name=payload.course_name,
            )
        except UpstreamTrafficError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        warnings.extend(ext_warnings)

        # Resolve or create target course
        if payload.course_id is not None:
            course = app_db.get_course(payload.course_id)
            if not course:
                raise HTTPException(status_code=404, detail="Target course not found.")
        else:
            fallback_code, fallback_name = _derive_course_label_from_url(payload.urls[0])
            code = (payload.course_code or batch.course_code_hint or fallback_code).strip()
            name = (payload.course_name or batch.course_name_hint or fallback_name).strip()
            professor = (payload.professor or batch.professor_hint or "").strip()
            course = app_db.create_course(
                code=code,
                name=name,
                professor=professor,
                color=payload.color,
                term=payload.term,
            )

        # Record fetched sources & associate events with the primary source
        primary_source_id: int | None = None
        source_id_by_url: dict[str, int] = {}
        for doc in crawl.documents:
            sid = app_db.record_source(
                course_id=course["id"],
                source_type=doc.source_type,
                url=doc.url,
                filename=doc.filename,
                content_hash=doc.content_hash,
                last_status="ok" if provider_used else "no_llm_key",
                raw_excerpt=doc.content[:2000],
            )
            if primary_source_id is None:
                primary_source_id = sid
            if doc.url:
                source_id_by_url[doc.url] = sid

        if not crawl.documents:
            for url in payload.urls:
                app_db.record_source(
                    course_id=course["id"],
                    source_type="url",
                    url=url,
                    last_status="error",
                    last_error="; ".join(warnings[:3]) if warnings else "No content fetched",
                )

        # Insert extracted events grouped by matching source URL
        events_added = 0
        events_skipped = 0
        if batch.events:
            grouped: dict[int | None, list[dict]] = {}
            for ev in batch.events:
                ev_dict = ev.model_dump()
                ev_dict["review_status"] = (
                    "approved" if ev_dict.get("confidence") == "high" else "needs_review"
                )
                sid = source_id_by_url.get(ev_dict.get("source_url") or "", primary_source_id)
                grouped.setdefault(sid, []).append(ev_dict)
            for sid, items in grouped.items():
                added, skipped = app_db.insert_events(course["id"], items, source_id=sid)
                events_added += added
                events_skipped += skipped

        refreshed_course = app_db.get_course(course["id"])
        return IngestResponse(
            course=CourseOut.model_validate(refreshed_course),
            pages_fetched=crawl.pages_fetched,
            pdfs_parsed=crawl.pdfs_parsed,
            events_added=events_added,
            events_skipped_duplicate=events_skipped,
            discovered_urls=crawl.discovered_urls,
            warnings=warnings,
            llm_provider_used=provider_used,
        )

    @app.post("/api/ingest/urls", response_model=IngestResponse)
    async def ingest_urls(request: Request, payload: UrlIngestRequest) -> IngestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        return await _ingest_urls_for_course(payload, active_extractor)

    @app.post("/api/ingest/batch", response_model=BatchUrlIngestResponse)
    async def ingest_batch_urls(
        request: Request,
        payload: BatchUrlIngestRequest,
    ) -> BatchUrlIngestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        if not active_extractor.provider:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Group import requires an AI API key. Add your own key in Settings "
                    "(top right) or use the AI Prompt tab for zero-key imports."
                ),
            )

        # Preserve order while trimming blanks & deduplicating
        seen: set[str] = set()
        clean_urls: list[str] = []
        for raw in payload.urls:
            u = raw.strip()
            if u and u not in seen:
                seen.add(u)
                clean_urls.append(u)

        if not clean_urls:
            raise HTTPException(status_code=400, detail="Please enter at least one valid URL.")

        results: list[BatchUrlItemResult] = []
        courses_created = 0
        succeeded = 0
        failed = 0
        total_events_added = 0

        for url in clean_urls:
            item_payload = UrlIngestRequest(
                urls=[url],
                term=payload.term,
                follow_links=payload.follow_links,
                max_linked_pages=payload.max_linked_pages,
            )
            try:
                res = await _ingest_urls_for_course(item_payload, active_extractor)
                results.append(
                    BatchUrlItemResult(
                        url=url,
                        ok=True,
                        course=res.course,
                        pages_fetched=res.pages_fetched,
                        pdfs_parsed=res.pdfs_parsed,
                        events_added=res.events_added,
                        events_skipped_duplicate=res.events_skipped_duplicate,
                        warnings=res.warnings,
                    )
                )
                courses_created += 1
                succeeded += 1
                total_events_added += res.events_added
            except HTTPException as exc:
                failed += 1
                results.append(BatchUrlItemResult(url=url, ok=False, error=str(exc.detail)))
            except Exception as exc:
                failed += 1
                results.append(BatchUrlItemResult(url=url, ok=False, error=str(exc)))

        return BatchUrlIngestResponse(
            courses_created=courses_created,
            succeeded=succeeded,
            failed=failed,
            total_events_added=total_events_added,
            results=results,
        )

    # ------------------------------------------------------------------
    # Ingestion: PDF upload
    # ------------------------------------------------------------------

    @app.post("/api/ingest/pdf", response_model=IngestResponse)
    async def ingest_pdf(
        request: Request,
        file: UploadFile = File(...),
        course_id: int | None = Form(default=None),
        course_code: str | None = Form(default=None),
        course_name: str | None = Form(default=None),
        professor: str = Form(default=""),
        color: str | None = Form(default=None),
        term: str = Form(default="Current Term"),
    ) -> IngestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        filename = file.filename or "syllabus.pdf"
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported.")

        raw_bytes = await file.read()
        if len(raw_bytes) > app_settings.scraper_max_upload_bytes:
            raise HTTPException(status_code=413, detail="PDF exceeds 10 MB upload limit.")

        try:
            text = extract_pdf_text(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        doc = FetchedDocument(
            source_type="pdf",
            url=None,
            filename=filename,
            title=filename,
            content=text,
            content_hash=sha256_text(text),
            is_pdf=True,
        )

        try:
            batch, provider_used, warnings = await active_extractor.extract(
                documents=[doc],
                course_code=course_code,
                course_name=course_name,
            )
        except UpstreamTrafficError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if course_id is not None:
            course = app_db.get_course(course_id)
            if not course:
                raise HTTPException(status_code=404, detail="Target course not found.")
        else:
            stem = Path(filename).stem.replace("_", " ").replace("-", " ").strip()
            code = (course_code or batch.course_code_hint or stem.upper()[:16] or "COURSE").strip()
            name = (course_name or batch.course_name_hint or stem.title()[:80] or "Uploaded Syllabus").strip()
            prof = (professor or batch.professor_hint or "").strip()
            course = app_db.create_course(
                code=code,
                name=name,
                professor=prof,
                color=color if color else None,
                term=term,
            )

        source_id = app_db.record_source(
            course_id=course["id"],
            source_type="pdf",
            filename=filename,
            content_hash=doc.content_hash,
            last_status="ok" if provider_used else "no_llm_key",
            raw_excerpt=text[:2000],
        )

        events_added = 0
        events_skipped = 0
        if batch.events:
            items = [
                {
                    **ev.model_dump(),
                    "review_status": "approved" if ev.confidence == "high" else "needs_review",
                }
                for ev in batch.events
            ]
            events_added, events_skipped = app_db.insert_events(course["id"], items, source_id=source_id)

        refreshed_course = app_db.get_course(course["id"])
        return IngestResponse(
            course=CourseOut.model_validate(refreshed_course),
            pages_fetched=0,
            pdfs_parsed=1,
            events_added=events_added,
            events_skipped_duplicate=events_skipped,
            discovered_urls=[],
            warnings=warnings,
            llm_provider_used=provider_used,
        )

    # ------------------------------------------------------------------
    # BYOK test + Zero-key Copy Prompt / Paste JSON mode
    # ------------------------------------------------------------------

    @app.post("/api/llm/test", response_model=LlmTestResponse)
    async def test_llm_key(request: Request) -> LlmTestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        try:
            provider, model = await active_extractor.test_connection()
        except UpstreamTrafficError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return LlmTestResponse(
            ok=True,
            provider=provider,
            model=model,
            message=f"Connected to {provider} ({model}) successfully.",
        )

    @app.post("/api/prompt/build", response_model=PromptBuildResponse)
    async def build_prompt_from_urls(request: Request, payload: PromptBuildRequest) -> PromptBuildResponse:
        rate_limiter.check(request)
        crawl = await crawl_course_urls(
            seed_urls=payload.urls,
            follow_links=payload.follow_links,
            max_linked_pages=payload.max_linked_pages,
            settings=app_settings,
        )
        if not crawl.documents:
            raise HTTPException(
                status_code=400,
                detail="; ".join(crawl.warnings) if crawl.warnings else "No readable content found at the provided URL(s).",
            )
        prompt = build_standalone_prompt(
            documents=crawl.documents,
            course_code=payload.course_code,
            course_name=payload.course_name,
        )
        return PromptBuildResponse(
            prompt=prompt,
            pages_fetched=crawl.pages_fetched,
            pdfs_parsed=crawl.pdfs_parsed,
            discovered_urls=crawl.discovered_urls,
            source_urls=[d.url for d in crawl.documents if d.url],
            warnings=crawl.warnings,
            char_count=len(prompt),
        )

    @app.post("/api/prompt/build-pdf", response_model=PromptBuildResponse)
    async def build_prompt_from_pdf(
        request: Request,
        file: UploadFile = File(...),
        course_code: str | None = Form(default=None),
        course_name: str | None = Form(default=None),
    ) -> PromptBuildResponse:
        rate_limiter.check(request)
        filename = file.filename or "syllabus.pdf"
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported.")
        raw_bytes = await file.read()
        if len(raw_bytes) > app_settings.scraper_max_upload_bytes:
            raise HTTPException(status_code=413, detail="PDF exceeds 10 MB upload limit.")
        try:
            text = extract_pdf_text(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        doc = FetchedDocument(
            source_type="pdf",
            url=None,
            filename=filename,
            title=filename,
            content=text,
            content_hash=sha256_text(text),
            is_pdf=True,
        )
        prompt = build_standalone_prompt(
            documents=[doc],
            course_code=course_code,
            course_name=course_name,
        )
        return PromptBuildResponse(
            prompt=prompt,
            pages_fetched=0,
            pdfs_parsed=1,
            discovered_urls=[],
            source_urls=[],
            warnings=[],
            char_count=len(prompt),
        )

    @app.post("/api/ingest/json", response_model=IngestResponse)
    async def ingest_pasted_json(payload: JsonIngestRequest) -> IngestResponse:
        default_url = payload.source_urls[0] if payload.source_urls else None
        try:
            batch, warnings = _parse_batch_safely(payload.raw_json, default_url=default_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if payload.course_id is not None:
            course = app_db.get_course(payload.course_id)
            if not course:
                raise HTTPException(status_code=404, detail="Target course not found.")
        else:
            fallback_code, fallback_name = (
                _derive_course_label_from_url(default_url)
                if default_url
                else ("COURSE", "Imported Course")
            )
            code = (payload.course_code or batch.course_code_hint or fallback_code).strip()
            name = (payload.course_name or batch.course_name_hint or fallback_name).strip()
            prof = (payload.professor or batch.professor_hint or "").strip()
            course = app_db.create_course(
                code=code,
                name=name,
                professor=prof,
                color=payload.color,
                term=payload.term,
            )

        primary_source_id: int | None = None
        if payload.source_urls:
            for url in payload.source_urls:
                sid = app_db.record_source(
                    course_id=course["id"],
                    source_type="url",
                    url=url,
                    last_status="prompt_import",
                )
                if primary_source_id is None:
                    primary_source_id = sid
        else:
            primary_source_id = app_db.record_source(
                course_id=course["id"],
                source_type="manual",
                last_status="prompt_import",
            )

        events_added = 0
        events_skipped = 0
        if batch.events:
            items = [
                {
                    **ev.model_dump(),
                    "review_status": "approved" if ev.confidence == "high" else "needs_review",
                }
                for ev in batch.events
            ]
            events_added, events_skipped = app_db.insert_events(
                course["id"], items, source_id=primary_source_id
            )

        refreshed_course = app_db.get_course(course["id"])
        return IngestResponse(
            course=CourseOut.model_validate(refreshed_course),
            pages_fetched=0,
            pdfs_parsed=0,
            events_added=events_added,
            events_skipped_duplicate=events_skipped,
            discovered_urls=[],
            warnings=warnings,
            llm_provider_used="manual_json",
        )

    # ------------------------------------------------------------------
    # Re-check & deadline change detection (Phase D)
    # ------------------------------------------------------------------

    @app.post("/api/courses/{course_id}/recheck", response_model=CourseRecheckResult)
    async def recheck_course(
        request: Request,
        course_id: int,
        force: bool = Query(default=False, description="Force AI re-extraction even if content hash is unchanged"),
    ) -> CourseRecheckResult:
        rate_limiter.check(request)
        return await run_course_recheck(
            course_id, force=force, llm_override=_extract_llm_override(request)
        )

    @app.post("/api/recheck-all", response_model=RecheckAllResponse)
    async def recheck_all(
        request: Request,
        force: bool = Query(default=False),
    ) -> RecheckAllResponse:
        rate_limiter.check(request)
        llm_override = _extract_llm_override(request)
        courses = app_db.list_courses()
        results: list[CourseRecheckResult] = []
        for course in courses:
            if not app_db.list_recheckable_sources(course["id"]):
                continue
            try:
                res = await run_course_recheck(course["id"], force=force, llm_override=llm_override)
            except HTTPException as exc:
                res = CourseRecheckResult(
                    course_id=course["id"],
                    course_code=course["code"],
                    sources_checked=0,
                    sources_unchanged=0,
                    sources_changed=0,
                    events_added=0,
                    events_updated=0,
                    changes_detected=0,
                    warnings=[str(exc.detail)],
                )
            results.append(res)

        return RecheckAllResponse(
            courses_checked=len(results),
            total_sources_checked=sum(r.sources_checked for r in results),
            total_sources_unchanged=sum(r.sources_unchanged for r in results),
            total_sources_changed=sum(r.sources_changed for r in results),
            total_events_added=sum(r.events_added for r in results),
            total_events_updated=sum(r.events_updated for r in results),
            total_changes_detected=sum(r.changes_detected for r in results),
            results=results,
        )

    @app.get("/api/changes", response_model=list[EventChangeOut])
    async def list_changes(
        course_id: int | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[dict]:
        return app_db.list_event_changes(course_id=course_id, limit=limit)

    @app.get("/api/events/{event_id}/changes", response_model=list[EventChangeOut])
    async def list_single_event_changes(event_id: int) -> list[dict]:
        if not app_db.get_event(event_id):
            raise HTTPException(status_code=404, detail="Event not found.")
        return app_db.list_event_changes(event_id=event_id, limit=50)

    @app.delete("/api/changes/{change_id}")
    async def dismiss_change(change_id: int) -> dict:
        if not app_db.delete_event_change(change_id):
            raise HTTPException(status_code=404, detail="Change record not found.")
        return {"deleted": True, "change_id": change_id}

    # ------------------------------------------------------------------
    # Stateless endpoints (used in STORAGE_MODE=browser; zero DB writes)
    # ------------------------------------------------------------------

    async def _stateless_extract_urls(
        urls: list[str],
        follow_links: bool,
        max_linked_pages: int,
        active_extractor: LLMExtractor,
        course_code: str | None = None,
        course_name: str | None = None,
    ) -> StatelessIngestResponse:
        crawl = await crawl_course_urls(
            seed_urls=urls,
            follow_links=follow_links,
            max_linked_pages=max_linked_pages,
            settings=app_settings,
        )
        warnings = list(crawl.warnings)
        try:
            batch, provider_used, ext_warnings = await active_extractor.extract(
                documents=crawl.documents,
                course_code=course_code,
                course_name=course_name,
            )
        except UpstreamTrafficError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        warnings.extend(ext_warnings)

        sources = [
            StatelessSourceItem(
                source_type=doc.source_type,  # type: ignore[arg-type]
                url=doc.url,
                filename=doc.filename,
                content_hash=doc.content_hash,
                last_status="ok" if provider_used else "no_llm_key",
            )
            for doc in crawl.documents
        ]
        return StatelessIngestResponse(
            course_code_hint=batch.course_code_hint,
            course_name_hint=batch.course_name_hint,
            professor_hint=batch.professor_hint,
            sources=sources,
            events=batch.events,
            pages_fetched=crawl.pages_fetched,
            pdfs_parsed=crawl.pdfs_parsed,
            discovered_urls=crawl.discovered_urls,
            warnings=warnings,
            llm_provider_used=provider_used,
        )

    @app.get("/api/stateless/demo")
    async def stateless_demo() -> dict:
        return build_demo_term_payload()

    @app.post("/api/stateless/ingest/urls", response_model=StatelessIngestResponse)
    async def stateless_ingest_urls(
        request: Request,
        payload: UrlIngestRequest,
    ) -> StatelessIngestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        return await _stateless_extract_urls(
            urls=payload.urls,
            follow_links=payload.follow_links,
            max_linked_pages=payload.max_linked_pages,
            active_extractor=active_extractor,
            course_code=payload.course_code,
            course_name=payload.course_name,
        )

    @app.post("/api/stateless/ingest/batch", response_model=StatelessBatchResponse)
    async def stateless_ingest_batch(
        request: Request,
        payload: BatchUrlIngestRequest,
    ) -> StatelessBatchResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        if not active_extractor.provider:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Group import requires an AI API key. Add your own key in Settings "
                    "(top right) or use the AI Prompt tab for zero-key imports."
                ),
            )

        seen: set[str] = set()
        clean_urls: list[str] = []
        for raw in payload.urls:
            u = raw.strip()
            if u and u not in seen:
                seen.add(u)
                clean_urls.append(u)
        if not clean_urls:
            raise HTTPException(status_code=400, detail="Please enter at least one valid URL.")

        results: list[StatelessBatchItemResult] = []
        succeeded = 0
        failed = 0
        for url in clean_urls:
            try:
                res = await _stateless_extract_urls(
                    urls=[url],
                    follow_links=payload.follow_links,
                    max_linked_pages=payload.max_linked_pages,
                    active_extractor=active_extractor,
                )
                results.append(StatelessBatchItemResult(url=url, ok=True, result=res))
                succeeded += 1
            except HTTPException as exc:
                results.append(StatelessBatchItemResult(url=url, ok=False, error=str(exc.detail)))
                failed += 1
            except Exception as exc:
                results.append(StatelessBatchItemResult(url=url, ok=False, error=str(exc)))
                failed += 1

        return StatelessBatchResponse(succeeded=succeeded, failed=failed, results=results)

    @app.post("/api/stateless/ingest/pdf", response_model=StatelessIngestResponse)
    async def stateless_ingest_pdf(
        request: Request,
        file: UploadFile = File(...),
        course_code: str | None = Form(default=None),
        course_name: str | None = Form(default=None),
    ) -> StatelessIngestResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        filename = file.filename or "syllabus.pdf"
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported.")
        raw_bytes = await file.read()
        if len(raw_bytes) > app_settings.scraper_max_upload_bytes:
            raise HTTPException(status_code=413, detail="PDF exceeds 10 MB upload limit.")
        try:
            text = extract_pdf_text(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        doc = FetchedDocument(
            source_type="pdf",
            url=None,
            filename=filename,
            title=filename,
            content=text,
            content_hash=sha256_text(text),
            is_pdf=True,
        )
        try:
            batch, provider_used, warnings = await active_extractor.extract(
                documents=[doc],
                course_code=course_code,
                course_name=course_name,
            )
        except UpstreamTrafficError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        return StatelessIngestResponse(
            course_code_hint=batch.course_code_hint,
            course_name_hint=batch.course_name_hint,
            professor_hint=batch.professor_hint,
            sources=[
                StatelessSourceItem(
                    source_type="pdf",
                    filename=filename,
                    content_hash=doc.content_hash,
                    last_status="ok" if provider_used else "no_llm_key",
                )
            ],
            events=batch.events,
            pages_fetched=0,
            pdfs_parsed=1,
            warnings=warnings,
            llm_provider_used=provider_used,
        )

    @app.post("/api/stateless/ingest/json", response_model=StatelessIngestResponse)
    async def stateless_ingest_json(payload: JsonIngestRequest) -> StatelessIngestResponse:
        default_url = payload.source_urls[0] if payload.source_urls else None
        try:
            batch, warnings = _parse_batch_safely(payload.raw_json, default_url=default_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        sources = [
            StatelessSourceItem(source_type="url", url=u, last_status="prompt_import")
            for u in payload.source_urls
        ]
        return StatelessIngestResponse(
            course_code_hint=batch.course_code_hint,
            course_name_hint=batch.course_name_hint,
            professor_hint=batch.professor_hint,
            sources=sources,
            events=batch.events,
            warnings=warnings,
            llm_provider_used="manual_json",
        )

    @app.post("/api/stateless/recheck", response_model=StatelessRecheckResponse)
    async def stateless_recheck(
        request: Request,
        payload: StatelessRecheckRequest,
    ) -> StatelessRecheckResponse:
        rate_limiter.check(request)
        active_extractor = extractor.with_override(_extract_llm_override(request))
        prev_hash_by_url = {s.url: s.content_hash for s in payload.sources}
        urls = [s.url for s in payload.sources if s.url.strip()]
        if not urls:
            return StatelessRecheckResponse(
                sources_checked=0,
                sources_unchanged=0,
                sources_changed=0,
                warnings=["No valid URL sources provided."],
            )

        crawl = await crawl_course_urls(
            seed_urls=urls,
            follow_links=False,
            max_linked_pages=0,
            settings=app_settings,
        )
        warnings = list(crawl.warnings)
        docs_to_extract: list[FetchedDocument] = []
        updated_sources: list[StatelessSourceItem] = []
        unchanged = 0
        changed = 0

        for doc in crawl.documents:
            prev_hash = prev_hash_by_url.get(doc.url or "")
            if not payload.force and prev_hash and prev_hash == doc.content_hash:
                unchanged += 1
                updated_sources.append(
                    StatelessSourceItem(
                        source_type=doc.source_type,  # type: ignore[arg-type]
                        url=doc.url,
                        filename=doc.filename,
                        content_hash=doc.content_hash,
                        last_status="unchanged",
                    )
                )
            else:
                changed += 1
                docs_to_extract.append(doc)

        extracted_events = []
        if docs_to_extract:
            try:
                batch, provider_used, ext_warnings = await active_extractor.extract(
                    documents=docs_to_extract,
                    course_code=payload.course_code,
                    course_name=payload.course_name,
                )
            except UpstreamTrafficError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            warnings.extend(ext_warnings)
            extracted_events = batch.events
            for doc in docs_to_extract:
                updated_sources.append(
                    StatelessSourceItem(
                        source_type=doc.source_type,  # type: ignore[arg-type]
                        url=doc.url,
                        filename=doc.filename,
                        content_hash=doc.content_hash,
                        last_status="updated" if provider_used else "no_llm_key",
                    )
                )

        return StatelessRecheckResponse(
            sources_checked=len(urls),
            sources_unchanged=unchanged,
            sources_changed=changed,
            updated_sources=updated_sources,
            events=extracted_events,
            warnings=warnings,
        )

    @app.post("/api/stateless/export/ics")
    async def stateless_export_ics(payload: StatelessIcsExportRequest) -> Response:
        ics_body = events_to_ics(
            [ev.model_dump() for ev in payload.events],
            calendar_name=payload.calendar_name,
        )
        filename = safe_ics_filename(payload.filename)
        return Response(
            content=ics_body,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _store_parsed_ics(
        parsed: ParsedIcsResult,
        term: str,
        source_url: str | None = None,
        filename: str | None = None,
    ) -> IcsImportResponse:
        existing_by_code = {c["code"].strip().upper(): c for c in app_db.list_courses()}
        courses_created = 0
        courses_updated = 0
        events_added = 0
        events_skipped = 0
        touched_courses: list[CourseOut] = []

        for group in parsed.courses:
            key = group.course_code.strip().upper()
            existing = existing_by_code.get(key)
            if existing is None:
                course = app_db.create_course(
                    code=group.course_code,
                    name=group.course_name,
                    professor="",
                    term=term,
                )
                existing_by_code[key] = course
                courses_created += 1
            else:
                course = existing
                courses_updated += 1

            sid = app_db.record_source(
                course_id=course["id"],
                source_type="url" if source_url else "manual",
                url=source_url,
                filename=filename,
                content_hash=parsed.content_hash,
                last_status="ics_import",
            )
            items = [{**ev.model_dump(), "review_status": "approved"} for ev in group.events]
            added, skipped = app_db.insert_events(course["id"], items, source_id=sid)
            events_added += added
            events_skipped += skipped
            refreshed = app_db.get_course(course["id"])
            if refreshed:
                touched_courses.append(CourseOut.model_validate(refreshed))

        return IcsImportResponse(
            courses_created=courses_created,
            courses_updated=courses_updated,
            events_added=events_added,
            events_skipped_duplicate=events_skipped,
            skipped_routine=parsed.skipped_events,
            courses=touched_courses,
            warnings=parsed.warnings,
        )

    def _to_ics_preview(
        parsed: ParsedIcsResult,
        source_url: str | None = None,
        filename: str | None = None,
    ) -> IcsImportPreviewResponse:
        return IcsImportPreviewResponse(
            source_url=source_url,
            filename=filename,
            content_hash=parsed.content_hash,
            total_events=parsed.total_events,
            skipped_events=parsed.skipped_events,
            courses=[
                ImportedCourseGroup(
                    course_code=g.course_code,
                    course_name=g.course_name,
                    events=g.events,
                )
                for g in parsed.courses
            ],
            warnings=parsed.warnings,
        )

    @app.post("/api/ingest/ics-url", response_model=IcsImportResponse)
    async def ingest_ics_url(request: Request, payload: IcsUrlImportRequest) -> IcsImportResponse:
        rate_limiter.check(request)
        try:
            final_url, parsed = await fetch_and_parse_ics_url(
                raw_url=payload.url,
                settings=app_settings,
                tz_offset_minutes=payload.tz_offset_minutes,
                skip_lectures=payload.skip_lectures,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to fetch calendar feed: {exc}") from exc
        return _store_parsed_ics(parsed, term=payload.term, source_url=final_url)

    @app.post("/api/ingest/ics-file", response_model=IcsImportResponse)
    async def ingest_ics_file(
        request: Request,
        file: UploadFile = File(...),
        term: str = Form(default="Current Term"),
        tz_offset_minutes: int | None = Form(default=None),
        skip_lectures: bool = Form(default=False),
    ) -> IcsImportResponse:
        rate_limiter.check(request)
        filename = file.filename or "calendar.ics"
        if not filename.lower().endswith(".ics"):
            raise HTTPException(status_code=400, detail="Only .ics calendar files are supported.")
        raw_bytes = await file.read()
        if len(raw_bytes) > app_settings.scraper_max_file_bytes:
            raise HTTPException(status_code=413, detail="Calendar file exceeds 5 MB limit.")
        decoded = raw_bytes.decode("utf-8", errors="replace")
        try:
            parsed = parse_ics_content(
                decoded,
                tz_offset_minutes=tz_offset_minutes,
                skip_lectures=skip_lectures,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _store_parsed_ics(parsed, term=term, filename=filename)

    @app.post("/api/stateless/ingest/ics-url", response_model=IcsImportPreviewResponse)
    async def stateless_ingest_ics_url(
        request: Request,
        payload: IcsUrlImportRequest,
    ) -> IcsImportPreviewResponse:
        rate_limiter.check(request)
        try:
            final_url, parsed = await fetch_and_parse_ics_url(
                raw_url=payload.url,
                settings=app_settings,
                tz_offset_minutes=payload.tz_offset_minutes,
                skip_lectures=payload.skip_lectures,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to fetch calendar feed: {exc}") from exc
        return _to_ics_preview(parsed, source_url=final_url)

    @app.post("/api/stateless/ingest/ics-file", response_model=IcsImportPreviewResponse)
    async def stateless_ingest_ics_file(
        request: Request,
        file: UploadFile = File(...),
        tz_offset_minutes: int | None = Form(default=None),
        skip_lectures: bool = Form(default=False),
    ) -> IcsImportPreviewResponse:
        rate_limiter.check(request)
        filename = file.filename or "calendar.ics"
        if not filename.lower().endswith(".ics"):
            raise HTTPException(status_code=400, detail="Only .ics calendar files are supported.")
        raw_bytes = await file.read()
        if len(raw_bytes) > app_settings.scraper_max_file_bytes:
            raise HTTPException(status_code=413, detail="Calendar file exceeds 5 MB limit.")
        decoded = raw_bytes.decode("utf-8", errors="replace")
        try:
            parsed = parse_ics_content(
                decoded,
                tz_offset_minutes=tz_offset_minutes,
                skip_lectures=skip_lectures,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _to_ics_preview(parsed, filename=filename)

    # ------------------------------------------------------------------
    # Demo & utility routes
    # ------------------------------------------------------------------

    @app.post("/api/demo/load")
    async def load_demo() -> dict:
        return seed_demo_term(app_db)

    @app.delete("/api/reset")
    async def reset_all() -> dict:
        with app_db.connect() as conn:
            conn.execute("DELETE FROM courses")
        return {"reset": True}

    return app


app = create_app()
