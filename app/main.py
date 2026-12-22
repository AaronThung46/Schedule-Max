"""FastAPI backend for Schedule Max."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.database import Database
from app.demo_data import seed_demo_term
from app.extractor import LLMExtractor
from app.ics_export import events_to_ics, safe_ics_filename
from app.schemas import (
    CourseCreate,
    CourseOut,
    CourseUpdate,
    EventCreate,
    EventOut,
    EventUpdate,
    IngestResponse,
    StatusResponse,
    UrlIngestRequest,
)
from app.scraper import FetchedDocument, crawl_course_urls, extract_pdf_text, sha256_text

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _derive_course_label_from_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    path_parts = [p for p in parsed.path.split("/") if p]
    slug = path_parts[-1] if path_parts else (parsed.hostname or "COURSE")
    slug = slug.replace(".html", "").replace(".pdf", "").replace("_", " ").replace("-", " ")
    code = slug.upper()[:16].strip() or "COURSE"
    name = slug.title()[:80].strip() or "Imported Course"
    return code, name


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    app_db = db or Database(app_settings.resolved_db_path())
    extractor = LLMExtractor(app_settings)

    app = FastAPI(
        title="Schedule Max",
        description="Consolidate course schedules, exams, and assignments from professor websites and syllabus PDFs.",
        version="0.1.0",
    )

    app.state.settings = app_settings
    app.state.db = app_db
    app.state.extractor = extractor

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend assets not found.")
        return FileResponse(index_path)

    @app.get("/api/status", response_model=StatusResponse)
    async def get_status() -> StatusResponse:
        stats = app_db.get_stats()
        provider = extractor.provider
        return StatusResponse(
            llm_configured=provider is not None,
            llm_provider=provider,
            llm_model=extractor.model_name,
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

        cal_name = "Schedule Max"
        filename = "schedule-max.ics"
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

    @app.post("/api/ingest/urls", response_model=IngestResponse)
    async def ingest_urls(payload: UrlIngestRequest) -> IngestResponse:
        crawl = await crawl_course_urls(
            seed_urls=payload.urls,
            follow_links=payload.follow_links,
            max_linked_pages=payload.max_linked_pages,
            settings=app_settings,
        )

        warnings = list(crawl.warnings)
        try:
            batch, provider_used, ext_warnings = await extractor.extract(
                documents=crawl.documents,
                course_code=payload.course_code,
                course_name=payload.course_name,
            )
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

    # ------------------------------------------------------------------
    # Ingestion: PDF upload
    # ------------------------------------------------------------------

    @app.post("/api/ingest/pdf", response_model=IngestResponse)
    async def ingest_pdf(
        file: UploadFile = File(...),
        course_id: int | None = Form(default=None),
        course_code: str | None = Form(default=None),
        course_name: str | None = Form(default=None),
        professor: str = Form(default=""),
        color: str | None = Form(default=None),
        term: str = Form(default="Current Term"),
    ) -> IngestResponse:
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
            batch, provider_used, warnings = await extractor.extract(
                documents=[doc],
                course_code=course_code,
                course_name=course_name,
            )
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
