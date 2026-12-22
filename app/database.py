"""SQLite database initialization and repository helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from app.schemas import COURSE_COLOR_PALETTE, compute_event_fingerprint

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    professor TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '#4f46e5',
    term TEXT NOT NULL DEFAULT 'Current Term',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('url', 'pdf', 'manual')),
    url TEXT,
    filename TEXT,
    content_hash TEXT,
    last_fetched_at TEXT,
    last_status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    raw_excerpt TEXT,
    FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL,
    source_id INTEGER,
    title TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('exam', 'hw', 'quiz', 'project', 'lecture', 'other')),
    due_date TEXT NOT NULL,
    due_time TEXT,
    end_date TEXT,
    location TEXT,
    weight TEXT,
    description TEXT,
    source_url TEXT,
    confidence TEXT NOT NULL DEFAULT 'medium' CHECK (confidence IN ('high', 'medium', 'low')),
    review_status TEXT NOT NULL DEFAULT 'approved' CHECK (review_status IN ('approved', 'needs_review', 'dismissed')),
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
    FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_fingerprint ON events (fingerprint);
CREATE INDEX IF NOT EXISTS idx_events_due_date ON events (due_date);
CREATE INDEX IF NOT EXISTS idx_events_course_id ON events (course_id);

-- Prepared for Phase D: deadline change detection
CREATE TABLE IF NOT EXISTS event_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    detected_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ------------------------------------------------------------------
    # Courses
    # ------------------------------------------------------------------

    def next_course_color(self) -> str:
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
        return COURSE_COLOR_PALETTE[count % len(COURSE_COLOR_PALETTE)]

    def create_course(
        self,
        code: str,
        name: str,
        professor: str = "",
        color: str | None = None,
        term: str = "Current Term",
    ) -> dict:
        chosen_color = color or self.next_course_color()
        now = utc_now_iso()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO courses (code, name, professor, color, term, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (code.strip(), name.strip(), professor.strip(), chosen_color, term.strip(), now),
            )
            course_id = cursor.lastrowid
        return self.get_course(course_id)  # type: ignore[return-value]

    def list_courses(self) -> list[dict]:
        today_str = date.today().isoformat()
        with self.connect() as conn:
            course_rows = conn.execute(
                """
                SELECT c.*,
                       COUNT(CASE WHEN e.review_status != 'dismissed' THEN 1 END) AS event_count,
                       COUNT(CASE WHEN e.review_status != 'dismissed' AND e.due_date >= ? THEN 1 END) AS upcoming_count
                FROM courses c
                LEFT JOIN events e ON e.course_id = c.id
                GROUP BY c.id
                ORDER BY c.code ASC, c.id ASC
                """,
                (today_str,),
            ).fetchall()

            source_rows = conn.execute(
                """
                SELECT s.*,
                       COUNT(e.id) AS event_count
                FROM sources s
                LEFT JOIN events e ON e.source_id = s.id AND e.review_status != 'dismissed'
                GROUP BY s.id
                ORDER BY s.id DESC
                """
            ).fetchall()

        sources_by_course: dict[int, list[dict]] = {}
        for s in source_rows:
            d = dict(s)
            d.pop("raw_excerpt", None)
            sources_by_course.setdefault(d["course_id"], []).append(d)

        result = []
        for row in course_rows:
            course = dict(row)
            course["sources"] = sources_by_course.get(course["id"], [])
            result.append(course)
        return result

    def get_course(self, course_id: int) -> dict | None:
        today_str = date.today().isoformat()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT c.*,
                       COUNT(CASE WHEN e.review_status != 'dismissed' THEN 1 END) AS event_count,
                       COUNT(CASE WHEN e.review_status != 'dismissed' AND e.due_date >= ? THEN 1 END) AS upcoming_count
                FROM courses c
                LEFT JOIN events e ON e.course_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (today_str, course_id),
            ).fetchone()
            if not row:
                return None

            source_rows = conn.execute(
                """
                SELECT s.*,
                       COUNT(e.id) AS event_count
                FROM sources s
                LEFT JOIN events e ON e.source_id = s.id AND e.review_status != 'dismissed'
                WHERE s.course_id = ?
                GROUP BY s.id
                ORDER BY s.id DESC
                """,
                (course_id,),
            ).fetchall()

        course = dict(row)
        sources = []
        for s in source_rows:
            d = dict(s)
            d.pop("raw_excerpt", None)
            sources.append(d)
        course["sources"] = sources
        return course

    def update_course(self, course_id: int, updates: dict) -> dict | None:
        allowed = {"code", "name", "professor", "color", "term"}
        filtered = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not filtered:
            return self.get_course(course_id)
        set_clause = ", ".join(f"{col} = ?" for col in filtered)
        values = list(filtered.values()) + [course_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE courses SET {set_clause} WHERE id = ?", values)
        return self.get_course(course_id)

    def delete_course(self, course_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------

    def list_recheckable_sources(self, course_id: int) -> list[dict]:
        """Return saved URL-backed sources (HTML pages or remote PDFs) for a course."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sources
                WHERE course_id = ?
                  AND url IS NOT NULL
                  AND TRIM(url) != ''
                  AND last_status != 'demo'
                ORDER BY id ASC
                """,
                (course_id,),
            ).fetchall()
        # Deduplicate by URL, keeping the most recent record
        by_url: dict[str, dict] = {}
        for row in rows:
            d = dict(row)
            by_url[d["url"]] = d
        return list(by_url.values())

    def update_source_fetch(
        self,
        source_id: int,
        last_status: str,
        content_hash: str | None = None,
        last_error: str | None = None,
        raw_excerpt: str | None = None,
    ) -> None:
        now = utc_now_iso()
        fields = ["last_fetched_at = ?", "last_status = ?", "last_error = ?"]
        values: list = [now, last_status, last_error]
        if content_hash is not None:
            fields.append("content_hash = ?")
            values.append(content_hash)
        if raw_excerpt is not None:
            fields.append("raw_excerpt = ?")
            values.append(raw_excerpt[:2000])
        values.append(source_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE sources SET {', '.join(fields)} WHERE id = ?", values)

    def record_source(
        self,
        course_id: int,
        source_type: str,
        url: str | None = None,
        filename: str | None = None,
        content_hash: str | None = None,
        last_status: str = "ok",
        last_error: str | None = None,
        raw_excerpt: str | None = None,
    ) -> int:
        now = utc_now_iso()
        excerpt = raw_excerpt[:2000] if raw_excerpt else None
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO sources
                    (course_id, source_type, url, filename, content_hash,
                     last_fetched_at, last_status, last_error, raw_excerpt)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    course_id,
                    source_type,
                    url,
                    filename,
                    content_hash,
                    now,
                    last_status,
                    last_error,
                    excerpt,
                ),
            )
            return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def insert_events(
        self,
        course_id: int,
        events: list[dict],
        source_id: int | None = None,
    ) -> tuple[int, int]:
        """Insert events while skipping duplicates. Returns (added, skipped)."""
        now = utc_now_iso()
        added = 0
        skipped = 0
        with self.connect() as conn:
            for item in events:
                fp = compute_event_fingerprint(
                    course_id=course_id,
                    title=item["title"],
                    due_date=item["due_date"],
                    event_type=item.get("event_type", "other"),
                )
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO events (
                        course_id, source_id, title, event_type, due_date, due_time,
                        end_date, location, weight, description, source_url,
                        confidence, review_status, fingerprint, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        course_id,
                        source_id,
                        item["title"].strip(),
                        item.get("event_type", "other"),
                        item["due_date"],
                        item.get("due_time"),
                        item.get("end_date"),
                        item.get("location"),
                        item.get("weight"),
                        item.get("description"),
                        item.get("source_url"),
                        item.get("confidence", "medium"),
                        item.get("review_status", "approved"),
                        fp,
                        now,
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    added += 1
                else:
                    skipped += 1
        return added, skipped

    def list_events(
        self,
        course_ids: list[int] | None = None,
        event_types: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
        include_dismissed: bool = False,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []

        if not include_dismissed:
            clauses.append("e.review_status != 'dismissed'")

        if course_ids:
            placeholders = ",".join("?" for _ in course_ids)
            clauses.append(f"e.course_id IN ({placeholders})")
            params.extend(course_ids)

        if event_types:
            placeholders = ",".join("?" for _ in event_types)
            clauses.append(f"e.event_type IN ({placeholders})")
            params.extend(event_types)

        if start_date:
            clauses.append("e.due_date >= ?")
            params.append(start_date)

        if end_date:
            clauses.append("e.due_date <= ?")
            params.append(end_date)

        if search:
            q = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(e.title) LIKE ? OR LOWER(COALESCE(e.description, '')) LIKE ? "
                "OR LOWER(c.code) LIKE ? OR LOWER(c.name) LIKE ?)"
            )
            params.extend([q, q, q, q])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT e.*,
                   c.code AS course_code,
                   c.name AS course_name,
                   c.color AS course_color,
                   c.professor AS professor
            FROM events e
            JOIN courses c ON c.id = e.course_id
            {where_sql}
            ORDER BY e.due_date ASC, COALESCE(e.due_time, '23:59') ASC, c.code ASC
        """
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_event(self, event_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT e.*,
                       c.code AS course_code,
                       c.name AS course_name,
                       c.color AS course_color,
                       c.professor AS professor
                FROM events e
                JOIN courses c ON c.id = e.course_id
                WHERE e.id = ?
                """,
                (event_id,),
            ).fetchone()
        return dict(row) if row else None

    def update_event(self, event_id: int, updates: dict) -> dict | None:
        """Update an event and recompute its deduplication fingerprint."""
        existing = self.get_event(event_id)
        if not existing:
            return None

        allowed = {
            "course_id",
            "title",
            "event_type",
            "due_date",
            "due_time",
            "end_date",
            "location",
            "weight",
            "description",
            "source_url",
            "confidence",
            "review_status",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed}
        if not filtered:
            return existing

        merged = {**existing, **filtered}
        new_fp = compute_event_fingerprint(
            course_id=int(merged["course_id"]),
            title=str(merged["title"]),
            due_date=str(merged["due_date"]),
            event_type=str(merged["event_type"]),
        )
        filtered["fingerprint"] = new_fp
        filtered["updated_at"] = utc_now_iso()

        set_clause = ", ".join(f"{col} = ?" for col in filtered)
        values = list(filtered.values()) + [event_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE events SET {set_clause} WHERE id = ?", values)
        return self.get_event(event_id)

    def approve_all_pending(self, course_ids: list[int] | None = None) -> int:
        """Approve all events currently marked needs_review."""
        now = utc_now_iso()
        with self.connect() as conn:
            if course_ids:
                placeholders = ",".join("?" for _ in course_ids)
                cur = conn.execute(
                    f"""
                    UPDATE events
                    SET review_status = 'approved', updated_at = ?
                    WHERE review_status = 'needs_review' AND course_id IN ({placeholders})
                    """,
                    [now, *course_ids],
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE events
                    SET review_status = 'approved', updated_at = ?
                    WHERE review_status = 'needs_review'
                    """,
                    (now,),
                )
            return cur.rowcount

    def record_event_change(
        self,
        event_id: int,
        field_name: str,
        old_value: str | None,
        new_value: str | None,
    ) -> dict:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO event_changes (event_id, field_name, old_value, new_value, detected_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (event_id, field_name, old_value, new_value, now),
            )
            change_id = int(cur.lastrowid)
        return {
            "id": change_id,
            "event_id": event_id,
            "field_name": field_name,
            "old_value": old_value,
            "new_value": new_value,
            "detected_at": now,
        }

    def list_event_changes(
        self,
        course_id: int | None = None,
        event_id: int | None = None,
        limit: int = 50,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if course_id is not None:
            clauses.append("e.course_id = ?")
            params.append(course_id)
        if event_id is not None:
            clauses.append("ch.event_id = ?")
            params.append(event_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 200)))
        sql = f"""
            SELECT ch.*,
                   e.course_id,
                   e.title AS event_title,
                   e.event_type,
                   c.code AS course_code,
                   c.color AS course_color
            FROM event_changes ch
            JOIN events e ON e.id = ch.event_id
            JOIN courses c ON c.id = e.course_id
            {where_sql}
            ORDER BY ch.id DESC
            LIMIT ?
        """
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def delete_event_change(self, change_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM event_changes WHERE id = ?", (change_id,))
            return cur.rowcount > 0

    def delete_event(self, event_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            return cur.rowcount > 0

    def get_stats(self) -> dict:
        today = date.today()
        today_str = today.isoformat()
        week_end_str = (today + timedelta(days=7)).isoformat()
        with self.connect() as conn:
            total_courses = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
            total_events = conn.execute(
                "SELECT COUNT(*) FROM events WHERE review_status != 'dismissed'"
            ).fetchone()[0]
            upcoming_exams = conn.execute(
                """
                SELECT COUNT(*) FROM events
                WHERE review_status != 'dismissed'
                  AND event_type = 'exam'
                  AND due_date >= ?
                """,
                (today_str,),
            ).fetchone()[0]
            due_this_week = conn.execute(
                """
                SELECT COUNT(*) FROM events
                WHERE review_status != 'dismissed'
                  AND due_date >= ? AND due_date <= ?
                """,
                (today_str, week_end_str),
            ).fetchone()[0]
            needs_review_count = conn.execute(
                "SELECT COUNT(*) FROM events WHERE review_status = 'needs_review'"
            ).fetchone()[0]
            recent_changes_count = conn.execute(
                "SELECT COUNT(*) FROM event_changes"
            ).fetchone()[0]
        return {
            "total_courses": total_courses,
            "total_events": total_events,
            "upcoming_exams": upcoming_exams,
            "due_this_week": due_this_week,
            "needs_review_count": needs_review_count,
            "recent_changes_count": recent_changes_count,
        }
