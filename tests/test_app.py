"""Tests for Schedule Sync API, scraper, extractor parsing, and database."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.change_detector import reconcile_course_events
from app.config import Settings
from app.database import Database
from app.extractor import LLMExtractor, LLMOverride, UpstreamTrafficError, _parse_batch_safely
from app.ics_export import escape_ics_text, events_to_ics, fold_ics_line
from app.ics_import import normalize_feed_url, parse_ics_content
from app.main import create_app
from app.schemas import ExtractedEvent, ExtractionBatch
from app.scraper import (
    CrawlResult,
    FetchedDocument,
    discover_relevant_links,
    html_to_clean_markdown,
    validate_safe_url,
)


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    settings = Settings(
        database_path=str(tmp_path / "test.db"),
        gemini_api_key="",
        openai_api_key="",
    )
    db = Database(tmp_path / "test.db")
    app = create_app(settings=settings, db=db)
    return TestClient(app)


def test_html_to_markdown_preserves_tables() -> None:
    html = """
    <html>
      <head><title>CS 101 Schedule</title></head>
      <body>
        <h1>Course Schedule</h1>
        <script>console.log('ignore me')</script>
        <table>
          <tr><th>Date</th><th>Assignment</th><th>Weight</th></tr>
          <tr><td>Oct 12</td><td>Midterm 1</td><td>25%</td></tr>
          <tr><td>Oct 19</td><td>HW 3</td><td>5%</td></tr>
        </table>
      </body>
    </html>
    """
    title, md = html_to_clean_markdown(html)
    assert title == "CS 101 Schedule"
    assert "ignore me" not in md
    assert "| Date | Assignment | Weight |" in md
    assert "| Oct 12 | Midterm 1 | 25% |" in md
    assert "| Oct 19 | HW 3 | 5% |" in md


def test_discover_relevant_links_prioritizes_syllabus_and_pdfs() -> None:
    html = """
    <html><body>
      <a href="/about.html">About Department</a>
      <a href="/cs101/syllabus.pdf">Course Syllabus (PDF)</a>
      <a href="/cs101/schedule.html">Detailed Schedule</a>
      <a href="/cs101/homeworks/hw4-sol.pdf">HW 4 Solutions</a>
      <a href="/cs101/slides/lec12.pdf">Lecture 12 Slides</a>
      <a href="/cs101/random-paper.pdf">Background Paper</a>
      <a href="https://other.org/logo.png">Logo</a>
      <a href="/cs101/homework.html">Homework Assignments</a>
    </body></html>
    """
    links = discover_relevant_links(html, "https://prof.example.edu/cs101/", max_links=5)
    assert "https://prof.example.edu/cs101/syllabus.pdf" in links
    assert "https://prof.example.edu/cs101/schedule.html" in links
    assert "https://prof.example.edu/cs101/homework.html" in links
    assert links[0] == "https://prof.example.edu/cs101/syllabus.pdf"
    assert all("hw4-sol" not in u for u in links)
    assert all("lec12" not in u for u in links)
    assert all("random-paper" not in u for u in links)
    assert all("about.html" not in u for u in links)
    assert all("logo.png" not in u for u in links)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost:8000/secret",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.10/router",
        "http://10.0.0.5/internal",
        "ftp://example.com/file.pdf",
    ],
)
def test_validate_safe_url_blocks_private_and_non_http(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_safe_url(bad_url)


def test_parse_llm_batch_skips_invalid_items() -> None:
    raw = """```json
    {
      "course_code_hint": "CS 320",
      "course_name_hint": "Algorithms",
      "professor_hint": "Prof. Patel",
      "events": [
        {
          "title": "Midterm Exam",
          "event_type": "exam",
          "due_date": "2026-11-03",
          "due_time": "14:00",
          "weight": "25%",
          "confidence": "high"
        },
        {
          "title": "Bad Date Item",
          "event_type": "hw",
          "due_date": "next friday"
        }
      ]
    }
    ```"""
    batch, warnings = _parse_batch_safely(raw, default_url="https://example.edu/cs320")
    assert batch.course_code_hint == "CS 320"
    assert len(batch.events) == 1
    assert batch.events[0].title == "Midterm Exam"
    assert batch.events[0].source_url == "https://example.edu/cs320"
    assert len(warnings) == 1


def test_parse_llm_batch_repairs_trailing_commas_and_truncation() -> None:
    trailing = """
    {
      "course_code_hint": "MATH 240",
      "events": [
        {
          "title": "Quiz 1",
          "event_type": "quiz",
          "due_date": "2026-10-15",
          "confidence": "high",
        },
      ],
    }
    """
    batch, warnings = _parse_batch_safely(trailing, default_url="https://example.edu/math240")
    assert len(batch.events) == 1
    assert batch.events[0].title == "Quiz 1"
    assert warnings == []

    truncated = """
    {
      "course_code_hint": "BIO 115",
      "events": [
        {
          "title": "Lab 1",
          "event_type": "hw",
          "due_date": "2026-10-20",
          "confidence": "high"
        },
        {
          "title": "Midterm Exam"
          "event_type": "exam",
          "due_date": "2026-10-28",
          "confidence": "high"
        },
        {
          "title": "Final Exam",
          "event_type": "exam",
          "due_date": "2026-12-
    """
    batch2, warnings2 = _parse_batch_safely(truncated, default_url="https://example.edu/bio115")
    assert len(batch2.events) == 1
    assert batch2.events[0].title == "Lab 1"
    assert batch2.course_code_hint == "BIO 115"
    assert any("recovered 1 event" in w for w in warnings2)


def test_parse_llm_batch_repairs_unescaped_quotes_and_markdown_urls() -> None:
    raw = """{
      "course_code_hint": "CSE 120",
      "course_name_hint": "Principles of Computer Operating Systems",
      "professor_hint": "Voelker",
      "events": [
        {
          "title": "Midterm Exam",
          "event_type": "exam",
          "due_date": "2026-10-27",
          "weight": "30%",
          "description": "One 8.5x11" double-sided page of notes allowed.",
          "source_url": "[https://cseweb.ucsd.edu/classes/fa26/cse120-001/](https://cseweb.ucsd.edu/classes/fa26/cse120-001/)",
          "confidence": "high"
        },
        {
          "title": "Final Exam",
          "event_type": "exam",
          "due_date": "2026-12-08",
          "due_time": "08:00",
          "location": "PC Theater",
          "weight": "35%",
          "description": "8:00-11:00am. One 8.5x11" double-sided page of notes allowed.",
          "source_url": "[https://cseweb.ucsd.edu/classes/fa26/cse120-001/](https://cseweb.ucsd.edu/classes/fa26/cse120-001/)",
          "confidence": "high"
        }
      ]
    }"""
    batch, warnings = _parse_batch_safely(raw)
    assert warnings == []
    assert batch.course_code_hint == "CSE 120"
    assert batch.professor_hint == "Voelker"
    assert len(batch.events) == 2
    assert batch.events[0].description == 'One 8.5x11" double-sided page of notes allowed.'
    assert batch.events[0].source_url == "https://cseweb.ucsd.edu/classes/fa26/cse120-001/"
    assert batch.events[1].due_time == "08:00"
    assert batch.events[1].location == "PC Theater"


def test_api_index_and_status(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Schedule Sync" in r.text

    status = client.get("/api/status").json()
    assert status["llm_configured"] is False
    assert status["total_courses"] == 0
    assert status["total_events"] == 0


def test_demo_seed_filter_and_delete_flow(client: TestClient) -> None:
    seeded = client.post("/api/demo/load")
    assert seeded.status_code == 200
    assert seeded.json()["courses_created"] == 4
    assert seeded.json()["events_added"] > 10

    courses = client.get("/api/courses").json()
    assert len(courses) == 4

    all_events = client.get("/api/events").json()
    exams = client.get("/api/events", params={"event_types": "exam"}).json()
    assert len(all_events) > len(exams) >= 3

    cs_course = next(c for c in courses if c["code"] == "CS 320")
    cs_events = client.get("/api/events", params={"course_ids": str(cs_course["id"])}).json()
    assert all(ev["course_code"] == "CS 320" for ev in cs_events)

    # Search filter (matches both title and description in MATH 240)
    hits = client.get("/api/events", params={"search": "Eigenvalues"}).json()
    assert len(hits) == 2
    assert all(h["course_code"] == "MATH 240" for h in hits)

    # Manual event + duplicate detection
    new_ev = {
        "course_id": cs_course["id"],
        "title": "Extra Credit Lab",
        "event_type": "hw",
        "due_date": "2026-12-30",
        "due_time": "23:59",
    }
    created = client.post("/api/events", json=new_ev)
    assert created.status_code == 201
    ev_id = created.json()["id"]

    dup = client.post("/api/events", json=new_ev)
    assert dup.status_code == 409

    deleted = client.delete(f"/api/events/{ev_id}")
    assert deleted.status_code == 200

    # Reset clears all courses and cascaded events
    assert client.delete("/api/reset").status_code == 200
    assert client.get("/api/courses").json() == []
    assert client.get("/api/events").json() == []


def test_ics_export_escaping_folding_and_late_night_clamp() -> None:
    assert escape_ics_text("Midterm, Part 1; Room A\\B\nBring ID") == (
        "Midterm\\, Part 1\\; Room A\\\\B\\nBring ID"
    )

    long_line = "DESCRIPTION:" + "A" * 120
    folded = fold_ics_line(long_line)
    parts = folded.split("\r\n")
    assert len(parts) >= 2
    assert len(parts[0].encode("utf-8")) <= 75
    assert parts[1].startswith(" ")
    assert parts[0] + "".join(p[1:] for p in parts[1:]) == long_line

    ics = events_to_ics(
        [
            {
                "id": 1,
                "fingerprint": "abc123",
                "course_code": "CS 320",
                "course_name": "Algorithms",
                "professor": "Prof. Patel",
                "title": "HW 4: DP, Graphs; Extra",
                "event_type": "hw",
                "due_date": "2026-11-10",
                "due_time": "23:59",
                "weight": "5%",
                "description": "Submit PDF on Gradescope.",
                "source_url": "https://example.edu/cs320",
            },
            {
                "id": 2,
                "fingerprint": "def456",
                "course_code": "MATH 240",
                "course_name": "Linear Algebra",
                "professor": "",
                "title": "Project Due",
                "event_type": "project",
                "due_date": "2026-11-12",
                "due_time": None,
            },
        ]
    )
    assert "BEGIN:VCALENDAR\r\n" in ics
    assert "END:VCALENDAR\r\n" in ics
    # 23:59 deadline stays on 20261110 (never rolls to 20261111)
    assert "DTSTART:20261110T235900" in ics
    assert "DTEND:20261110T235900" in ics
    # All-day event uses exclusive next-day DTEND
    assert "DTSTART;VALUE=DATE:20261112" in ics
    assert "DTEND;VALUE=DATE:20261113" in ics
    assert "UID:schedule-sync-abc123@schedule-sync.local" in ics


def test_api_export_ics_endpoints(client: TestClient) -> None:
    client.post("/api/demo/load")
    courses = client.get("/api/courses").json()
    cs_course = next(c for c in courses if c["code"] == "CS 320")

    # Full consolidated export
    full_resp = client.get("/api/export/ics")
    assert full_resp.status_code == 200
    assert full_resp.headers["content-type"].startswith("text/calendar")
    assert "schedule-sync.ics" in full_resp.headers["content-disposition"]
    assert full_resp.text.count("BEGIN:VEVENT") > 10

    # Per-course export
    cs_resp = client.get("/api/export/ics", params={"course_ids": str(cs_course["id"])})
    assert cs_resp.status_code == 200
    assert "CS-320.ics" in cs_resp.headers["content-disposition"]
    assert "[CS 320]" in cs_resp.text
    assert "[MATH 240]" not in cs_resp.text

    # Filtered by event type
    exam_resp = client.get("/api/export/ics", params={"event_types": "exam"})
    assert exam_resp.status_code == 200
    assert "Midterm" in exam_resp.text or "Final" in exam_resp.text
    assert "Problem Set" not in exam_resp.text

    # Single-event export
    first_event = client.get("/api/events").json()[0]
    single_resp = client.get(f"/api/events/{first_event['id']}/ics")
    assert single_resp.status_code == 200
    assert single_resp.text.count("BEGIN:VEVENT") == 1
    assert ".ics" in single_resp.headers["content-disposition"]

    assert client.get("/api/events/99999/ics").status_code == 404


def test_event_edit_review_dismiss_and_approve_all(client: TestClient) -> None:
    client.post("/api/demo/load")

    # Demo term seeds 1 low-confidence event as needs_review
    status = client.get("/api/status").json()
    assert status["needs_review_count"] == 1

    events = client.get("/api/events").json()
    target = next(ev for ev in events if ev["review_status"] == "needs_review")

    # Edit title, date, clear time, and approve
    patched = client.patch(
        f"/api/events/{target['id']}",
        json={
            "title": "Updated Seminar Questions",
            "due_date": "2026-12-28",
            "due_time": "",
            "review_status": "approved",
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["title"] == "Updated Seminar Questions"
    assert body["due_date"] == "2026-12-28"
    assert body["due_time"] is None
    assert body["review_status"] == "approved"

    assert client.get("/api/status").json()["needs_review_count"] == 0

    # Dismiss hides event from default listing and .ics export
    dismissed = client.patch(
        f"/api/events/{target['id']}",
        json={"review_status": "dismissed"},
    )
    assert dismissed.status_code == 200
    active_ids = [ev["id"] for ev in client.get("/api/events").json()]
    assert target["id"] not in active_ids

    with_dismissed_ids = [
        ev["id"] for ev in client.get("/api/events", params={"include_dismissed": "true"}).json()
    ]
    assert target["id"] in with_dismissed_ids

    ics_text = client.get("/api/export/ics").text
    assert "Updated Seminar Questions" not in ics_text

    # Flag two events for review and approve all
    first_two = client.get("/api/events").json()[:2]
    for ev in first_two:
        assert (
            client.patch(f"/api/events/{ev['id']}", json={"review_status": "needs_review"}).status_code
            == 200
        )
    assert client.get("/api/status").json()["needs_review_count"] == 2

    bulk = client.post("/api/events/approve-all")
    assert bulk.status_code == 200
    assert bulk.json()["approved_count"] == 2
    assert client.get("/api/status").json()["needs_review_count"] == 0

    # Duplicate update returns 409
    ev_a, ev_b = first_two
    dup_resp = client.patch(
        f"/api/events/{ev_b['id']}",
        json={
            "course_id": ev_a["course_id"],
            "title": ev_a["title"],
            "event_type": ev_a["event_type"],
            "due_date": ev_a["due_date"],
        },
    )
    assert dup_resp.status_code == 409


def test_reconcile_detects_moved_deadlines_and_new_events(tmp_path: Path) -> None:
    db = Database(tmp_path / "reconcile.db")
    course = db.create_course(code="CS 320", name="Algorithms", professor="Prof. Patel")
    db.insert_events(
        course["id"],
        [
            {
                "title": "Midterm Exam 1",
                "event_type": "exam",
                "due_date": "2026-11-10",
                "due_time": "14:00",
                "location": "Hall A",
                "weight": "20%",
                "confidence": "high",
                "review_status": "approved",
            },
            {
                "title": "HW 1",
                "event_type": "hw",
                "due_date": "2026-11-01",
                "due_time": "23:59",
                "confidence": "high",
                "review_status": "dismissed",
            },
        ],
    )

    rec = reconcile_course_events(
        db=db,
        course_id=course["id"],
        extracted_events=[
            # Moved date + room change
            {
                "title": "Midterm Exam 1",
                "event_type": "exam",
                "due_date": "2026-11-17",
                "due_time": "14:00",
                "location": "Hall B",
                "weight": None,  # sparse scrape should NOT wipe existing "20%"
                "confidence": "high",
            },
            # Dismissed event should stay untouched
            {
                "title": "HW 1",
                "event_type": "hw",
                "due_date": "2026-11-03",
                "due_time": "23:59",
                "confidence": "high",
            },
            # Brand-new event
            {
                "title": "Quiz 2",
                "event_type": "quiz",
                "due_date": "2026-11-20",
                "confidence": "medium",
            },
        ],
    )

    assert rec.events_updated == 1
    assert rec.events_added == 1
    assert rec.changes_detected == 2  # due_date + location

    events = db.list_events(course_ids=[course["id"]], include_dismissed=True)
    midterm = next(ev for ev in events if ev["title"] == "Midterm Exam 1")
    assert midterm["due_date"] == "2026-11-17"
    assert midterm["location"] == "Hall B"
    assert midterm["weight"] == "20%"
    assert midterm["review_status"] == "needs_review"

    hw1 = next(ev for ev in events if ev["title"] == "HW 1")
    assert hw1["due_date"] == "2026-11-01"
    assert hw1["review_status"] == "dismissed"

    quiz = next(ev for ev in events if ev["title"] == "Quiz 2")
    assert quiz["review_status"] == "needs_review"

    changes = db.list_event_changes(course_id=course["id"])
    assert len(changes) == 2
    by_field = {c["field_name"]: (c["old_value"], c["new_value"]) for c in changes}
    assert by_field["due_date"] == ("2026-11-10", "2026-11-17")
    assert by_field["location"] == ("Hall A", "Hall B")


def test_api_recheck_uses_content_hash_and_logs_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(database_path=str(tmp_path / "recheck.db"), gemini_api_key="fake-key")
    db = Database(tmp_path / "recheck.db")
    app = create_app(settings=settings, db=db)
    client = TestClient(app)

    course = db.create_course(code="MATH 240", name="Linear Algebra")
    url = "https://example.edu/math240/schedule"
    db.record_source(
        course_id=course["id"],
        source_type="url",
        url=url,
        content_hash="hash-v1",
        last_status="ok",
    )
    db.insert_events(
        course["id"],
        [
            {
                "title": "Midterm 1",
                "event_type": "exam",
                "due_date": "2026-11-05",
                "confidence": "high",
                "review_status": "approved",
            }
        ],
    )

    extract_calls = 0

    async def fake_crawl_unchanged(**_kwargs):
        return CrawlResult(
            documents=[
                FetchedDocument(
                    source_type="url",
                    url=url,
                    filename=None,
                    title="Schedule",
                    content="unchanged",
                    content_hash="hash-v1",
                )
            ],
            pages_fetched=1,
        )

    async def fake_crawl_changed(**_kwargs):
        return CrawlResult(
            documents=[
                FetchedDocument(
                    source_type="url",
                    url=url,
                    filename=None,
                    title="Schedule",
                    content="moved midterm",
                    content_hash="hash-v2",
                )
            ],
            pages_fetched=1,
        )

    async def fake_extract(**_kwargs):
        nonlocal extract_calls
        extract_calls += 1
        return (
            ExtractionBatch(
                events=[
                    ExtractedEvent(
                        title="Midterm 1",
                        event_type="exam",
                        due_date="2026-11-12",
                        confidence="high",
                    )
                ]
            ),
            "gemini",
            [],
        )

    import app.main as main_mod

    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl_unchanged)
    monkeypatch.setattr(app.state.extractor, "extract", fake_extract)

    # First re-check: hash unchanged -> skips LLM extraction
    r1 = client.post(f"/api/courses/{course['id']}/recheck")
    assert r1.status_code == 200
    assert r1.json()["sources_unchanged"] == 1
    assert r1.json()["changes_detected"] == 0
    assert extract_calls == 0

    # Second re-check: hash changed -> calls LLM, records deadline change
    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl_changed)
    r2 = client.post(f"/api/courses/{course['id']}/recheck")
    assert r2.status_code == 200
    assert r2.json()["sources_changed"] == 1
    assert r2.json()["changes_detected"] == 1
    assert extract_calls == 1

    changes = client.get("/api/changes").json()
    assert len(changes) == 1
    assert changes[0]["field_name"] == "due_date"
    assert changes[0]["old_value"] == "2026-11-05"
    assert changes[0]["new_value"] == "2026-11-12"
    assert client.get("/api/status").json()["recent_changes_count"] == 1

    ev_id = changes[0]["event_id"]
    assert len(client.get(f"/api/events/{ev_id}/changes").json()) == 1

    # Acknowledge change
    assert client.delete(f"/api/changes/{changes[0]['id']}").status_code == 200
    assert client.get("/api/changes").json() == []


def test_byok_override_headers_and_ssrf_guard(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    base = LLMExtractor(Settings(gemini_api_key="", openai_api_key=""))
    assert base.provider is None

    scoped_gemini = base.with_override(
        LLMOverride(provider="gemini", api_key="user-gem-key", model="gemini-3.5-flash")
    )
    assert scoped_gemini.provider == "gemini"
    assert scoped_gemini.model_name == "gemini-3.5-flash"

    scoped_openai = base.with_override(
        LLMOverride(
            provider="openai",
            api_key="user-groq-key",
            model="llama-3.3-70b-versatile",
            base_url="https://api.groq.com/openai/v1",
        )
    )
    assert scoped_openai.provider == "openai"
    assert scoped_openai.settings.openai_base_url == "https://api.groq.com/openai/v1"

    # Blocks private base URLs (SSRF guard) and unsupported providers
    bad_base = client.post(
        "/api/llm/test",
        headers={
            "X-LLM-Provider": "openai",
            "X-LLM-Api-Key": "secret",
            "X-LLM-Base-Url": "http://127.0.0.1:9999/v1",
        },
    )
    assert bad_base.status_code == 400

    bad_prov = client.post(
        "/api/llm/test",
        headers={"X-LLM-Provider": "unknown", "X-LLM-Api-Key": "secret"},
    )
    assert bad_prov.status_code == 400

    # Valid BYOK test succeeds when upstream responds cleanly
    async def fake_test(self):
        return (self.provider, self.model_name)

    monkeypatch.setattr(LLMExtractor, "test_connection", fake_test)
    ok_resp = client.post(
        "/api/llm/test",
        headers={
            "X-LLM-Provider": "gemini",
            "X-LLM-Api-Key": "user-key",
            "X-LLM-Model": "gemini-3.5-flash",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["ok"] is True
    assert ok_resp.json()["provider"] == "gemini"


def test_prompt_build_and_pasted_json_ingest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.main as main_mod

    async def fake_crawl(**_kwargs):
        return CrawlResult(
            documents=[
                FetchedDocument(
                    source_type="url",
                    url="https://example.edu/econ101/syllabus",
                    filename=None,
                    title="ECON 101 Syllabus",
                    content="| Date | Item |\n| Oct 15 | Midterm |",
                    content_hash="abc123",
                )
            ],
            pages_fetched=1,
        )

    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl)

    built = client.post(
        "/api/prompt/build",
        json={"urls": ["https://example.edu/econ101/syllabus"], "follow_links": True},
    )
    assert built.status_code == 200
    data = built.json()
    assert data["pages_fetched"] == 1
    assert "ECON 101 Syllabus" in data["prompt"]
    assert "| Oct 15 | Midterm |" in data["prompt"]
    assert data["source_urls"] == ["https://example.edu/econ101/syllabus"]

    # Paste fenced JSON reply from any AI chat
    pasted = """Sure! Here's your schedule:
```json
{
  "course_code_hint": "ECON 101",
  "course_name_hint": "Intro Microeconomics",
  "professor_hint": "Prof. Lee",
  "events": [
    {
      "title": "Midterm Exam",
      "event_type": "exam",
      "due_date": "2026-10-15",
      "weight": "25%",
      "confidence": "high"
    },
    {
      "title": "Policy Essay",
      "event_type": "project",
      "due_date": "2026-11-02",
      "confidence": "medium"
    }
  ]
}
```"""
    ingested = client.post(
        "/api/ingest/json",
        json={
            "source_urls": data["source_urls"],
            "raw_json": pasted,
        },
    )
    assert ingested.status_code == 200
    body = ingested.json()
    assert body["course"]["code"] == "ECON 101"
    assert body["events_added"] == 2
    assert body["llm_provider_used"] == "manual_json"

    events = client.get("/api/events").json()
    essay = next(ev for ev in events if ev["title"] == "Policy Essay")
    assert essay["review_status"] == "needs_review"

    # Re-importing same JSON skips duplicates cleanly
    dup = client.post(
        "/api/ingest/json",
        json={
            "course_id": body["course"]["id"],
            "source_urls": data["source_urls"],
            "raw_json": pasted,
        },
    )
    assert dup.status_code == 200
    assert dup.json()["events_added"] == 0
    assert dup.json()["events_skipped_duplicate"] == 2


def test_api_batch_ingest_requires_key_and_handles_partial_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.main as main_mod

    # Without any API key (server or BYOK header), batch import returns 400
    no_key = client.post(
        "/api/ingest/batch",
        json={"urls": ["https://example.edu/cs120/"]},
    )
    assert no_key.status_code == 400

    async def fake_crawl(seed_urls, **_kwargs):
        url = seed_urls[0]
        return CrawlResult(
            documents=[
                FetchedDocument(
                    source_type="url",
                    url=url,
                    filename=None,
                    title=url,
                    content="Schedule content",
                    content_hash=f"hash-{url}",
                )
            ],
            pages_fetched=1,
        )

    async def fake_extract(self, documents, **_kwargs):
        url = documents[0].url or ""
        if "broken" in url:
            raise RuntimeError("Upstream error for broken site")
        if "cs120" in url:
            return (
                ExtractionBatch(
                    course_code_hint="CSE 120",
                    course_name_hint="Operating Systems",
                    professor_hint="Voelker",
                    events=[
                        ExtractedEvent(
                            title="Project 0",
                            event_type="project",
                            due_date="2026-10-02",
                            confidence="high",
                        )
                    ],
                ),
                "gemini",
                [],
            )
        return (
            ExtractionBatch(
                course_code_hint="MATH 240",
                course_name_hint="Linear Algebra",
                events=[
                    ExtractedEvent(
                        title="Midterm 1",
                        event_type="exam",
                        due_date="2026-10-20",
                        confidence="high",
                    )
                ],
            ),
            "gemini",
            [],
        )

    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl)
    monkeypatch.setattr(LLMExtractor, "extract", fake_extract)

    resp = client.post(
        "/api/ingest/batch",
        headers={"X-LLM-Provider": "gemini", "X-LLM-Api-Key": "user-key"},
        json={
            "term": "Fall 2026",
            "urls": [
                "https://example.edu/cs120/",
                "https://example.edu/cs120/",  # duplicate should be deduped
                "https://example.edu/broken/",
                "https://example.edu/math240/",
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 3
    assert body["succeeded"] == 2
    assert body["failed"] == 1
    assert body["courses_created"] == 2
    assert body["total_events_added"] == 2

    codes = {c["code"] for c in client.get("/api/courses").json()}
    assert codes == {"CSE 120", "MATH 240"}


def test_stateless_browser_mode_and_rate_limiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.main as main_mod

    settings = Settings(
        storage_mode="browser",
        database_path=str(tmp_path / "stateless.db"),
        rate_limit_per_minute=2,
        gemini_api_key="",
        openai_api_key="",
    )
    db = Database(tmp_path / "stateless.db")
    app = create_app(settings=settings, db=db)
    client = TestClient(app)

    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/api/status").json()["storage_mode"] == "browser"

    # Demo payload returned without writing to SQLite
    demo = client.get("/api/stateless/demo").json()
    assert len(demo["courses"]) == 4
    assert db.list_courses() == []

    # Stateless JSON ingest parses cleanly without DB write
    json_resp = client.post(
        "/api/stateless/ingest/json",
        json={
            "source_urls": ["https://example.edu/cs101"],
            "raw_json": '{"course_code_hint":"CS 101","events":[{"title":"Midterm","event_type":"exam","due_date":"2026-11-01","confidence":"high"}]}',
        },
    )
    assert json_resp.status_code == 200
    assert json_resp.json()["course_code_hint"] == "CS 101"
    assert len(json_resp.json()["events"]) == 1
    assert db.list_courses() == []

    # Stateless ICS export returns valid calendar
    ics_resp = client.post(
        "/api/stateless/export/ics",
        json={
            "calendar_name": "Browser Cal",
            "filename": "browser-cal.ics",
            "events": [
                {
                    "course_code": "CS 101",
                    "course_name": "Intro CS",
                    "title": "Midterm",
                    "event_type": "exam",
                    "due_date": "2026-11-01",
                }
            ],
        },
    )
    assert ics_resp.status_code == 200
    assert "BEGIN:VCALENDAR" in ics_resp.text
    assert "browser-cal.ics" in ics_resp.headers["content-disposition"]

    # Stateless re-check skips unchanged hash & rate-limits after 2 calls/min
    async def fake_crawl(**_kwargs):
        return CrawlResult(
            documents=[
                FetchedDocument(
                    source_type="url",
                    url="https://example.edu/cs101",
                    filename=None,
                    title="CS 101",
                    content="unchanged",
                    content_hash="same-hash",
                )
            ],
            pages_fetched=1,
        )

    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl)
    req_body = {"sources": [{"url": "https://example.edu/cs101", "content_hash": "same-hash"}]}
    r1 = client.post("/api/stateless/recheck", json=req_body)
    r2 = client.post("/api/stateless/recheck", json=req_body)
    r3 = client.post("/api/stateless/recheck", json=req_body)
    assert r1.status_code == 200
    assert r1.json()["sources_unchanged"] == 1
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers


SAMPLE_CANVAS_ICS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//Canvas//Calendar//EN\r
BEGIN:VEVENT\r
UID:ev1@canvas\r
DTSTART:20261016T065900Z\r
SUMMARY:Homework 2: Threads\\, Locks & Semaphores [CSE 120 - Fall 2026]\r
DESCRIPTION:Submit on Gradescope\\nNo late submissions\r
LOCATION:Gradescope\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:ev2@canvas\r
DTSTART;VALUE=DATE:20261028\r
SUMMARY:Midterm Exam [CSE 120 - Fall 2026]\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:ev3@canvas\r
DTSTART:20261020T180000Z\r
SUMMARY:Weekly Office Hours [MATH 240 - Fall 2026]\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:ev4@sync\r
DTSTART:20261022T230000\r
SUMMARY:[MATH 240] Quiz 3: Eigenvalues\r
END:VEVENT\r
END:VCALENDAR\r
"""


def test_ics_import_parser_handles_canvas_formats_and_tz() -> None:
    assert (
        normalize_feed_url("webcal://93.184.216.34/feeds/calendars/user_1.ics")
        == "https://93.184.216.34/feeds/calendars/user_1.ics"
    )
    with pytest.raises(ValueError):
        normalize_feed_url("webcal://127.0.0.1/private.ics")

    # tz_offset_minutes=420 (PDT, UTC-7) converts 2026-10-16T06:59Z -> 2026-10-15 23:59 local!
    parsed = parse_ics_content(SAMPLE_CANVAS_ICS, tz_offset_minutes=420, skip_lectures=True)
    assert parsed.total_events == 3
    assert parsed.skipped_events == 1

    by_code = {c.course_code: c for c in parsed.courses}
    assert set(by_code.keys()) == {"CSE 120", "MATH 240"}

    cse_events = {e.title: e for e in by_code["CSE 120"].events}
    hw2 = cse_events["Homework 2: Threads, Locks & Semaphores"]
    assert hw2.event_type == "hw"
    assert hw2.due_date == "2026-10-15"
    assert hw2.due_time == "23:59"
    assert hw2.location == "Gradescope"
    assert hw2.description == "Submit on Gradescope\nNo late submissions"

    midterm = cse_events["Midterm Exam"]
    assert midterm.event_type == "exam"
    assert midterm.due_date == "2026-10-28"
    assert midterm.due_time is None

    quiz = by_code["MATH 240"].events[0]
    assert quiz.event_type == "quiz"
    assert quiz.title == "Quiz 3: Eigenvalues"
    assert quiz.due_date == "2026-10-22"
    assert quiz.due_time == "23:00"


def test_api_ics_file_and_url_import_endpoints(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.main as main_mod

    # SQLite file upload import + dedupe
    r1 = client.post(
        "/api/ingest/ics-file",
        files={"file": ("canvas.ics", SAMPLE_CANVAS_ICS.encode("utf-8"), "text/calendar")},
        data={"term": "Fall 2026", "tz_offset_minutes": "420", "skip_lectures": "true"},
    )
    assert r1.status_code == 200
    body = r1.json()
    assert body["courses_created"] == 2
    assert body["events_added"] == 3
    assert body["skipped_routine"] == 1

    # Re-uploading same .ics skips duplicates cleanly
    r2 = client.post(
        "/api/ingest/ics-file",
        files={"file": ("canvas.ics", SAMPLE_CANVAS_ICS.encode("utf-8"), "text/calendar")},
        data={"term": "Fall 2026", "tz_offset_minutes": "420", "skip_lectures": "true"},
    )
    assert r2.status_code == 200
    assert r2.json()["events_added"] == 0
    assert r2.json()["events_skipped_duplicate"] == 3

    # URL feed import (webcal:// mocked)
    async def fake_fetch_ics(**_kwargs):
        return (
            "https://canvas.example.edu/feeds/calendars/user_1.ics",
            parse_ics_content(SAMPLE_CANVAS_ICS, tz_offset_minutes=420, skip_lectures=False),
        )

    monkeypatch.setattr(main_mod, "fetch_and_parse_ics_url", fake_fetch_ics)

    r3 = client.post(
        "/api/ingest/ics-url",
        json={
            "url": "webcal://canvas.example.edu/feeds/calendars/user_1.ics",
            "tz_offset_minutes": 420,
            "skip_lectures": False,
        },
    )
    assert r3.status_code == 200
    assert r3.json()["events_added"] == 1  # only the office hours event was new

    # Stateless preview endpoint works identically without touching SQLite
    preview = client.post(
        "/api/stateless/ingest/ics-url",
        json={"url": "webcal://canvas.example.edu/feeds/calendars/user_1.ics"},
    )
    assert preview.status_code == 200
    assert preview.json()["total_events"] == 4
    assert len(preview.json()["courses"]) == 2


def test_llm_fallback_chain_and_503_handling(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import app.main as main_mod

    # Default model chains match requested budget primary + fallback pairs
    gem = LLMExtractor(Settings(_env_file=None, gemini_api_key="k"))
    assert gem.model_chain() == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

    oai = LLMExtractor(Settings(_env_file=None, openai_api_key="k"))
    assert oai.model_chain() == ["gpt-6-luna", "gpt-6.1-terra"]

    ant = LLMExtractor(Settings(_env_file=None, anthropic_api_key="k"))
    assert ant.model_chain() == ["claude-haiku-5-5", "claude-sonnet-5-6"]

    # BYOK override supports Anthropic & custom fallback model header
    scoped = gem.with_override(
        LLMOverride(
            provider="anthropic",
            api_key="user-ant-key",
            model="claude-haiku-5-5",
            fallback_model="claude-sonnet-5-6",
        )
    )
    assert scoped.provider == "anthropic"
    assert scoped.model_chain() == ["claude-haiku-5-5", "claude-sonnet-5-6"]

    # Scenario 1: Primary hits 503 traffic error -> succeeds on fallback
    calls: list[str] = []

    async def fake_gemini_fallback(self, _prompt, model=None):
        calls.append(model)
        if model == "gemini-3.5-flash-lite":
            raise UpstreamTrafficError("503 overloaded")
        return (
            '{"course_code_hint":"CS 101","events":[{"title":"Midterm","event_type":"exam","due_date":"2027-01-15","confidence":"high"}]}',
            [],
        )

    monkeypatch.setattr(LLMExtractor, "_call_gemini", fake_gemini_fallback)
    doc = FetchedDocument(
        source_type="url",
        url="https://example.edu/cs101",
        filename=None,
        title="CS 101",
        content="Midterm Jan 15, 2027",
        content_hash="h1",
    )
    batch, prov, warnings = asyncio.run(gem.extract([doc]))
    assert calls == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert prov == "gemini"
    assert len(batch.events) == 1
    assert any("fallback 'gemini-3.8-flash'" in w for w in warnings)

    # Scenario 2: Both primary and fallback hit 503 -> HTTP 503 returned
    async def fake_gemini_all_busy(self, _prompt, model=None):
        raise UpstreamTrafficError(f"{model} 503 overloaded")

    async def fake_crawl(**_kwargs):
        return CrawlResult(documents=[doc], pages_fetched=1)

    monkeypatch.setattr(LLMExtractor, "_call_gemini", fake_gemini_all_busy)
    monkeypatch.setattr(main_mod, "crawl_course_urls", fake_crawl)

    resp = client.post(
        "/api/ingest/urls",
        headers={
            "X-LLM-Provider": "gemini",
            "X-LLM-Api-Key": "user-key",
            "X-LLM-Model": "gemini-3.5-flash-lite",
            "X-LLM-Fallback-Model": "gemini-3.8-flash",
        },
        json={"urls": ["https://example.edu/cs101"]},
    )
    assert resp.status_code == 503
    assert "gemini-3.5-flash-lite" in resp.json()["detail"]
    assert "gemini-3.8-flash" in resp.json()["detail"]
    assert "Retry" in resp.json()["detail"]
