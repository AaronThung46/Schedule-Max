"""Sample term seeder so users can explore the consolidated calendar immediately."""

from __future__ import annotations

from datetime import date, timedelta

from app.database import Database


def build_demo_term_payload() -> dict:
    """Return the demo term definition (courses + events) without writing to SQLite."""
    today = date.today()

    def rel(days: int) -> str:
        return (today + timedelta(days=days)).isoformat()

    term_label = f"Demo Term ({today.strftime('%b %Y')})"
    return {
        "term": term_label,
        "courses": _demo_courses(rel),
    }


def seed_demo_term(db: Database) -> dict:
    """Create 4 realistic courses with events anchored around today's date."""
    payload = build_demo_term_payload()
    term_label = payload["term"]
    demo_courses = payload["courses"]

    courses_created = 0
    events_added = 0
    for cdata in demo_courses:
        course = db.create_course(
            code=cdata["code"],
            name=cdata["name"],
            professor=cdata["professor"],
            color=cdata["color"],
            term=term_label,
        )
        source_id = db.record_source(
            course_id=course["id"],
            source_type="url",
            url=cdata["source_url"],
            last_status="demo",
            raw_excerpt="Seeded sample course schedule for previewing Schedule Sync.",
        )
        enriched = [
            {
                **ev,
                "source_url": cdata["source_url"],
                "review_status": "needs_review" if ev.get("confidence") == "low" else "approved",
            }
            for ev in cdata["events"]
        ]
        added, _ = db.insert_events(course["id"], enriched, source_id=source_id)
        courses_created += 1
        events_added += added

    return {"courses_created": courses_created, "events_added": events_added}


def _demo_courses(rel) -> list[dict]:
    """Build demo courses relative to today's date."""
    return [
        {
            "code": "CS 320",
            "name": "Algorithms & Data Structures",
            "professor": "Prof. Maya Patel",
            "color": "#4f46e5",
            "source_url": "https://example.edu/~mpatel/cs320/schedule",
            "events": [
                {
                    "title": "HW 4: Dynamic Programming",
                    "event_type": "hw",
                    "due_date": rel(1),
                    "due_time": "23:59",
                    "weight": "5%",
                    "description": "Problems 1–5 on bottom-up DP and memoization. Submit PDF on Gradescope.",
                    "confidence": "high",
                },
                {
                    "title": "Quiz 3: Greedy Algorithms",
                    "event_type": "quiz",
                    "due_date": rel(5),
                    "due_time": "10:30",
                    "location": "Gates Hall 120",
                    "weight": "4%",
                    "description": "Closed-book 20-minute quiz covering Huffman coding and interval scheduling.",
                    "confidence": "high",
                },
                {
                    "title": "HW 5: Graph Shortest Paths",
                    "event_type": "hw",
                    "due_date": rel(9),
                    "due_time": "23:59",
                    "weight": "5%",
                    "description": "Implement Dijkstra and Bellman-Ford variants in Python.",
                    "confidence": "high",
                },
                {
                    "title": "Midterm Exam 2",
                    "event_type": "exam",
                    "due_date": rel(14),
                    "due_time": "14:00",
                    "location": "Auditorium B",
                    "weight": "20%",
                    "description": "Covers DP, greedy algorithms, and graph traversal. One 8.5x11 cheat sheet allowed.",
                    "confidence": "high",
                },
                {
                    "title": "Final Exam",
                    "event_type": "exam",
                    "due_date": rel(33),
                    "due_time": "09:00",
                    "location": "Auditorium B",
                    "weight": "30%",
                    "description": "Cumulative final exam.",
                    "confidence": "medium",
                },
            ],
        },
        {
            "code": "MATH 240",
            "name": "Linear Algebra",
            "professor": "Prof. David Chen",
            "color": "#059669",
            "source_url": "https://example.edu/~dchen/math240/syllabus.pdf",
            "events": [
                {
                    "title": "Problem Set 6: Eigenvalues",
                    "event_type": "hw",
                    "due_date": rel(-2),
                    "due_time": "17:00",
                    "weight": "3%",
                    "description": "Chapter 5.1–5.3, exercises 2, 6, 11, 14, 19.",
                    "confidence": "high",
                },
                {
                    "title": "Problem Set 7: Orthogonality",
                    "event_type": "hw",
                    "due_date": rel(4),
                    "due_time": "17:00",
                    "weight": "3%",
                    "description": "Gram-Schmidt process and least-squares approximations.",
                    "confidence": "high",
                },
                {
                    "title": "Midterm 2",
                    "event_type": "exam",
                    "due_date": rel(11),
                    "due_time": "18:30",
                    "location": "Science Center 304",
                    "weight": "25%",
                    "description": "No calculators. Covers determinants, eigenvalues, and diagonalization.",
                    "confidence": "high",
                },
                {
                    "title": "Problem Set 8: SVD & PCA",
                    "event_type": "hw",
                    "due_date": rel(20),
                    "due_time": "17:00",
                    "weight": "3%",
                    "description": "Singular value decomposition proofs and MATLAB/Python notebook.",
                    "confidence": "medium",
                },
            ],
        },
        {
            "code": "BIO 115",
            "name": "Molecular Biology",
            "professor": "Prof. Hannah Brooks",
            "color": "#0891b2",
            "source_url": "https://example.edu/bio115/calendar.html",
            "events": [
                {
                    "title": "Lab Report 3: PCR Assay",
                    "event_type": "hw",
                    "due_date": rel(2),
                    "due_time": "23:59",
                    "weight": "8%",
                    "description": "Include gel electrophoresis figure, controls analysis, and error discussion.",
                    "confidence": "high",
                },
                {
                    "title": "Reading Quiz 5: Transcription",
                    "event_type": "quiz",
                    "due_date": rel(7),
                    "due_time": "09:00",
                    "weight": "2%",
                    "description": "Short online quiz before lecture covering Chapter 12.",
                    "confidence": "high",
                },
                {
                    "title": "Group Poster Draft",
                    "event_type": "project",
                    "due_date": rel(16),
                    "due_time": "16:00",
                    "location": "Biotech Lab 201",
                    "weight": "10%",
                    "description": "Upload PDF draft for peer feedback session.",
                    "confidence": "medium",
                },
                {
                    "title": "Final Poster Presentation",
                    "event_type": "project",
                    "due_date": rel(26),
                    "due_time": "13:30",
                    "location": "Biotech Atrium",
                    "weight": "15%",
                    "description": "5-minute pitch + Q&A with TAs and faculty.",
                    "confidence": "high",
                },
            ],
        },
        {
            "code": "HIST 210",
            "name": "Modern European History",
            "professor": "Prof. Lucas Meyer",
            "color": "#d97706",
            "source_url": "https://example.edu/~lmeyer/hist210/",
            "events": [
                {
                    "title": "Primary Source Essay #2",
                    "event_type": "project",
                    "due_date": rel(4),
                    "due_time": "23:59",
                    "weight": "15%",
                    "description": "1,800 words analyzing two post-1945 diplomatic speeches.",
                    "confidence": "high",
                },
                {
                    "title": "Seminar Discussion Questions",
                    "event_type": "hw",
                    "due_date": rel(12),
                    "due_time": "12:00",
                    "weight": "3%",
                    "description": "Post two discussion questions on the week 7 readings.",
                    "confidence": "low",
                },
                {
                    "title": "Final Exam Essay Packet",
                    "event_type": "exam",
                    "due_date": rel(30),
                    "due_time": "23:59",
                    "weight": "30%",
                    "description": "Take-home essay exam covering Cold War through European integration.",
                    "confidence": "high",
                },
            ],
        },
    ]
