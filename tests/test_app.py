"""Tests for Schedule Max API, scraper, extractor parsing, and database."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.extractor import _parse_batch_safely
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
