"""Reconcile freshly scraped events against existing course events to detect changes."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from app.database import Database
from app.schemas import compute_event_fingerprint

TRACKED_FIELDS = ("due_date", "due_time", "location", "weight")


def _normalize_title_key(title: str) -> str:
    cleaned = re.sub(r"\s+", " ", title.strip().lower())
    return re.sub(r"[^a-z0-9 ]", "", cleaned)


def _norm_val(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = str(val).strip()
    return stripped if stripped else None


@dataclass
class ReconcileResult:
    events_added: int = 0
    events_updated: int = 0
    events_unchanged: int = 0
    changes_detected: int = 0
    change_records: list[dict] = field(default_factory=list)


def reconcile_course_events(
    db: Database,
    course_id: int,
    extracted_events: list[dict],
    source_id_by_url: dict[str, int] | None = None,
    default_source_id: int | None = None,
) -> ReconcileResult:
    """Compare extracted events against stored events for a course.

    - Exact fingerprint matches check secondary fields (time, location, weight).
    - Normalized (event_type, title) matches detect moved deadlines (due_date changes).
    - Unmatched items are inserted as new events.
    - Every field change is recorded in `event_changes` and flags the event as `needs_review`.
    """
    result = ReconcileResult()
    existing = db.list_events(course_ids=[course_id], include_dismissed=True)

    by_fp: dict[str, dict] = {}
    by_title_type: dict[tuple[str, str], list[dict]] = {}
    for ev in existing:
        fp = ev.get("fingerprint") or compute_event_fingerprint(
            course_id=course_id,
            title=ev["title"],
            due_date=ev["due_date"],
            event_type=ev["event_type"],
        )
        by_fp[fp] = ev
        key = (ev["event_type"], _normalize_title_key(ev["title"]))
        by_title_type.setdefault(key, []).append(ev)

    matched_existing_ids: set[int] = set()

    for raw in extracted_events:
        title = raw["title"].strip()
        event_type = raw.get("event_type", "other")
        due_date = raw["due_date"]
        fp = compute_event_fingerprint(course_id, title, due_date, event_type)
        key = (event_type, _normalize_title_key(title))

        # 1) Exact match (same course, type, title, date)
        match = by_fp.get(fp)
        # 2) Moved-deadline match (same course, type, title, different date)
        if match is None:
            candidates = [
                c for c in by_title_type.get(key, []) if c["id"] not in matched_existing_ids
            ]
            if len(candidates) == 1:
                match = candidates[0]

        if match is not None:
            matched_existing_ids.add(match["id"])
            # Skip updating events the user explicitly dismissed
            if match["review_status"] == "dismissed":
                result.events_unchanged += 1
                continue

            diffs: list[tuple[str, str | None, str | None]] = []
            updates: dict = {}
            for field_name in TRACKED_FIELDS:
                old_v = _norm_val(match.get(field_name))
                new_v = _norm_val(raw.get(field_name))
                # Don't wipe an existing non-empty field with null from a sparser scrape
                if new_v is None and old_v is not None and field_name != "due_date":
                    continue
                if old_v != new_v:
                    diffs.append((field_name, old_v, new_v))
                    updates[field_name] = new_v

            if diffs:
                updates["review_status"] = "needs_review"
                try:
                    updated_ev = db.update_event(match["id"], updates)
                except sqlite3.IntegrityError:
                    # Target fingerprint already exists; skip conflicting rename/move
                    result.events_unchanged += 1
                    continue
                if updated_ev:
                    by_fp[updated_ev["fingerprint"]] = updated_ev
                for field_name, old_v, new_v in diffs:
                    rec = db.record_event_change(
                        event_id=match["id"],
                        field_name=field_name,
                        old_value=old_v,
                        new_value=new_v,
                    )
                    result.change_records.append(rec)
                    result.changes_detected += 1
                result.events_updated += 1
            else:
                result.events_unchanged += 1
            continue

        # 3) New event discovered
        sid = default_source_id
        if source_id_by_url and raw.get("source_url"):
            sid = source_id_by_url.get(raw["source_url"], default_source_id)
        item = {
            **raw,
            "review_status": "approved" if raw.get("confidence") == "high" else "needs_review",
        }
        added, _ = db.insert_events(course_id=course_id, events=[item], source_id=sid)
        if added:
            result.events_added += 1
            # Track in lookup maps so duplicates within the same batch aren't double-counted
            by_fp[fp] = {**item, "id": -1, "fingerprint": fp}
        else:
            result.events_unchanged += 1

    return result
