"""Tests for Schedule Max API, scraper, extractor parsing, and database."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.extractor import _parse_batch_safely
from app.ics_export import escape_ics_text, events_to_ics, fold_ics_line
from app.main import create_app
from app.scraper import (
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
      <a href="https://other.org/logo.png">Logo</a>
      <a href="/cs101/homework.html">Homework Assignments</a>
    </body></html>
    """
    links = discover_relevant_links(html, "https://prof.example.edu/cs101/", max_links=5)
    assert "https://prof.example.edu/cs101/syllabus.pdf" in links
    assert "https://prof.example.edu/cs101/schedule.html" in links
    assert "https://prof.example.edu/cs101/homework.html" in links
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


def test_api_index_and_status(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Schedule Max" in r.text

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
    assert "UID:schedule-max-abc123@schedule-max.local" in ics


def test_api_export_ics_endpoints(client: TestClient) -> None:
    client.post("/api/demo/load")
    courses = client.get("/api/courses").json()
    cs_course = next(c for c in courses if c["code"] == "CS 320")

    # Full consolidated export
    full_resp = client.get("/api/export/ics")
    assert full_resp.status_code == 200
    assert full_resp.headers["content-type"].startswith("text/calendar")
    assert "schedule-max.ics" in full_resp.headers["content-disposition"]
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
