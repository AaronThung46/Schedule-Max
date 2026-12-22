"""RFC 5545 (.ics) iCalendar export builder for Schedule Sync."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

TYPE_LABELS = {
    "exam": "Exam",
    "hw": "Homework",
    "quiz": "Quiz",
    "project": "Project",
    "lecture": "Lecture",
    "other": "Other",
}


def escape_ics_text(value: str) -> str:
    """Escape text according to RFC 5545 Section 3.3.11."""
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def fold_ics_line(line: str, max_octets: int = 75) -> str:
    """Fold a content line to at most 75 UTF-8 octets per RFC 5545 Section 3.1."""
    encoded = line.encode("utf-8")
    if len(encoded) <= max_octets:
        return line

    parts: list[str] = []
    current_chars: list[str] = []
    current_bytes = 0
    limit = max_octets

    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if current_bytes + ch_bytes > limit and current_chars:
            parts.append("".join(current_chars))
            current_chars = [ch]
            current_bytes = ch_bytes
            limit = max_octets - 1  # account for leading space on continuation lines
        else:
            current_chars.append(ch)
            current_bytes += ch_bytes

    if current_chars:
        parts.append("".join(current_chars))

    return "\r\n ".join(parts)


def safe_ics_filename(name: str) -> str:
    """Produce a safe download filename ending in .ics."""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-.")
    if not slug:
        slug = "schedule-sync"
    if not slug.lower().endswith(".ics"):
        slug = f"{slug}.ics"
    return slug


def _build_description(ev: dict) -> str:
    lines: list[str] = []
    type_label = TYPE_LABELS.get(ev.get("event_type", "other"), "Other")
    course_line = f"{ev['course_code']} — {ev['course_name']}"
    lines.append(f"Course: {course_line}")
    lines.append(f"Type: {type_label}")
    if ev.get("professor"):
        lines.append(f"Professor: {ev['professor']}")
    if ev.get("weight"):
        lines.append(f"Weight: {ev['weight']}")
    if ev.get("description"):
        lines.append("")
        lines.append(ev["description"].strip())
    if ev.get("source_url"):
        lines.append("")
        lines.append(f"Source: {ev['source_url']}")
    return "\n".join(lines)


def _format_event_lines(ev: dict, dtstamp: str) -> list[str]:
    uid_key = ev.get("fingerprint") or f"event-{ev['id']}"
    uid = f"schedule-sync-{uid_key}@schedule-sync.local"

    summary = f"[{ev['course_code']}] {ev['title']}"
    description = _build_description(ev)
    type_label = TYPE_LABELS.get(ev.get("event_type", "other"), "Other")

    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{dtstamp}",
    ]

    due_date_obj = date.fromisoformat(ev["due_date"])
    due_time_str = ev.get("due_time")

    if due_time_str and re.match(r"^\d{2}:\d{2}$", due_time_str):
        hour, minute = (int(part) for part in due_time_str.split(":"))
        start_dt = datetime.combine(due_date_obj, time(hour, minute))
        duration_mins = 60 if ev.get("event_type") in ("exam", "lecture") else 30
        end_dt = start_dt + timedelta(minutes=duration_mins)
        # Keep late-night deadlines (e.g. 23:59) on the same calendar day
        end_of_day = datetime.combine(due_date_obj, time(23, 59))
        if end_dt > end_of_day:
            end_dt = end_of_day

        lines.append(f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}")
        lines.append(f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}")
    else:
        end_date_obj = due_date_obj
        if ev.get("end_date") and re.match(r"^\d{4}-\d{2}-\d{2}$", ev["end_date"]):
            parsed_end = date.fromisoformat(ev["end_date"])
            if parsed_end >= due_date_obj:
                end_date_obj = parsed_end
        # RFC 5545 all-day DTEND is exclusive
        exclusive_end = end_date_obj + timedelta(days=1)
        lines.append(f"DTSTART;VALUE=DATE:{due_date_obj.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{exclusive_end.strftime('%Y%m%d')}")

    lines.append(f"SUMMARY:{escape_ics_text(summary)}")
    lines.append(f"DESCRIPTION:{escape_ics_text(description)}")
    if ev.get("location"):
        lines.append(f"LOCATION:{escape_ics_text(ev['location'])}")
    if ev.get("source_url"):
        lines.append(f"URL:{ev['source_url']}")
    categories = f"{escape_ics_text(ev['course_code'])},{escape_ics_text(type_label)}"
    lines.append(f"CATEGORIES:{categories}")
    lines.append("STATUS:CONFIRMED")
    lines.append("END:VEVENT")
    return lines


def events_to_ics(events: list[dict], calendar_name: str = "Schedule Sync") -> str:
    """Serialize a list of event dicts into an RFC 5545 .ics calendar string."""
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Schedule Sync//Course Schedule Consolidator//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_ics_text(calendar_name)}",
    ]

    for ev in events:
        lines.extend(_format_event_lines(ev, dtstamp))

    lines.append("END:VCALENDAR")
    folded = [fold_ics_line(line) for line in lines]
    return "\r\n".join(folded) + "\r\n"
