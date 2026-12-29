"""Pure-Python RFC 5545 (.ics / webcal) importer tailored for Canvas calendar feeds."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx

from app.config import Settings
from app.schemas import EventType, ExtractedEvent
from app.scraper import _fetch_single_url, sha256_text, validate_safe_url

_TYPE_KEYWORDS: list[tuple[EventType, str]] = [
    ("exam", r"\b(final\s+exam|midterm|exam|test)\b"),
    ("quiz", r"\b(quiz|reading\s+check|pop\s+quiz)\b"),
    ("hw", r"\b(homework|hw\s*\d*|problem\s+set|pset|lab\s+report|assignment|worksheet)\b"),
    ("project", r"\b(project|essay|paper|poster|presentation|milestone|capstone)\b"),
    ("hw", r"\b(lab|discussion|pre-?lab)\b"),
    ("lecture", r"\b(lecture|office\s+hours?|recitation|seminar|review\s+session)\b"),
]

_KNOWN_TYPE_CATEGORIES = {"exam", "homework", "quiz", "project", "lecture", "other"}


@dataclass
class ParsedIcsCourse:
    course_code: str
    course_name: str
    events: list[ExtractedEvent] = field(default_factory=list)


@dataclass
class ParsedIcsResult:
    courses: list[ParsedIcsCourse] = field(default_factory=list)
    total_events: int = 0
    skipped_events: int = 0
    content_hash: str = ""
    warnings: list[str] = field(default_factory=list)


def normalize_feed_url(raw_url: str) -> str:
    """Convert webcal:// / webcals:// feed URLs to https:// and validate safely."""
    url = raw_url.strip()
    if not url:
        raise ValueError("Calendar feed URL cannot be empty.")
    if re.match(r"^webcals?://", url, flags=re.IGNORECASE):
        url = re.sub(r"^webcals?://", "https://", url, flags=re.IGNORECASE)
    return validate_safe_url(url)


def unfold_ics_lines(raw_text: str) -> list[str]:
    """Unfold RFC 5545 folded content lines (lines starting with space or tab)."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    unfolded: list[str] = []
    for line in raw_lines:
        if (line.startswith(" ") or line.startswith("\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def unescape_ics_text(value: str) -> str:
    """Unescape RFC 5545 TEXT escapes."""
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in (",", ";", "\\"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_property(line: str) -> tuple[str, dict[str, str], str] | None:
    """Split an ICS property line into (NAME, {param: val}, raw_value)."""
    if ":" not in line:
        return None
    # Split on first colon outside double quotes
    in_quotes = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx <= 0:
        return None

    left = line[:colon_idx]
    value = line[colon_idx + 1 :]
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_ics_datetime(
    raw_value: str,
    params: dict[str, str],
    tz_offset_minutes: int | None = None,
) -> tuple[str, str | None] | None:
    """Parse DTSTART into (YYYY-MM-DD, HH:MM or None).

    `tz_offset_minutes` matches JS `Date.getTimezoneOffset()` (minutes behind UTC,
    e.g. PST = 480, PDT = 420, EST = 300). Applied only to UTC `Z` timestamps.
    """
    val = raw_value.strip()
    is_date_only = params.get("VALUE", "").upper() == "DATE" or bool(re.match(r"^\d{8}$", val))
    if is_date_only:
        m = re.match(r"^(\d{4})(\d{2})(\d{2})$", val)
        if not m:
            return None
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", None

    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z)?$", val)
    if not m:
        return None
    year, month, day, hour, minute = (int(m.group(i)) for i in range(1, 6))
    second = int(m.group(6)) if m.group(6) else 0
    is_utc = bool(m.group(7))

    try:
        dt = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None

    if is_utc and tz_offset_minutes is not None:
        # JS getTimezoneOffset() returns (UTC - local) in minutes, so local = UTC - offset
        local_tz = timezone(timedelta(minutes=-tz_offset_minutes))
        dt = dt.replace(tzinfo=timezone.utc).astimezone(local_tz)

    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")


def _clean_course_code(raw_tag: str) -> tuple[str, str]:
    """Turn Canvas bracket tags like 'CSE 120 - Fall 2026' into (code, name)."""
    cleaned = re.sub(r"\s+", " ", raw_tag).strip()
    # Match common course code patterns like "CSE 120", "MATH 240A", "CS320", "BIO-115"
    code_match = re.match(r"^([A-Za-z]{2,8})\s*[-_]?\s*(\d{1,4}[A-Za-z]?)\b", cleaned)
    if code_match:
        code = f"{code_match.group(1).upper()} {code_match.group(2).upper()}"
        return code, cleaned[:120]
    short = cleaned.upper()[:16].strip() or "IMPORTED"
    return short, cleaned[:120] or "Imported Calendar"


def extract_course_and_title(summary: str, categories: str | None = None) -> tuple[str, str, str]:
    """Extract (course_code, course_name, clean_title) from an ICS event summary."""
    title = summary.strip()

    # Canvas format: "Assignment Name [CSE 120 - Fall 2026]"
    trailing = re.match(r"^(.+?)\s*\[([^\]]{2,80})\]\s*$", title)
    if trailing:
        clean_title = trailing.group(1).strip() or title
        code, name = _clean_course_code(trailing.group(2))
        return code, name, clean_title[:200]

    # Schedule Sync / bracket-prefix format: "[CS 320] Midterm Exam 2"
    leading = re.match(r"^\[([^\]]{2,40})\]\s*(.+)$", title)
    if leading:
        clean_title = leading.group(2).strip() or title
        code, name = _clean_course_code(leading.group(1))
        return code, name, clean_title[:200]

    # Fallback: CATEGORIES property
    if categories:
        for cat in categories.split(","):
            c_clean = cat.strip()
            if c_clean and c_clean.lower() not in _KNOWN_TYPE_CATEGORIES:
                code, name = _clean_course_code(c_clean)
                return code, name, title[:200]

    return "CANVAS", "Imported Calendar", title[:200]


def classify_event_type(title: str, description: str | None = None) -> EventType:
    """Heuristically classify an ICS event into exam/hw/quiz/project/lecture/other."""
    hay = f"{title} {(description or '')[:200]}".lower()
    for ev_type, pattern in _TYPE_KEYWORDS:
        if re.search(pattern, hay):
            return ev_type
    return "other"


def parse_ics_content(
    ics_text: str,
    source_url: str | None = None,
    tz_offset_minutes: int | None = None,
    skip_lectures: bool = False,
) -> ParsedIcsResult:
    """Parse an RFC 5545 .ics calendar string into course-grouped ExtractedEvents."""
    result = ParsedIcsResult(content_hash=sha256_text(ics_text))
    if "BEGIN:VCALENDAR" not in ics_text.upper() and "BEGIN:VEVENT" not in ics_text.upper():
        raise ValueError("File or URL does not appear to be a valid .ics calendar.")

    lines = unfold_ics_lines(ics_text)
    courses_by_code: dict[str, ParsedIcsCourse] = {}

    in_event = False
    current_props: list[tuple[str, dict[str, str], str]] = []

    def finalize_event(props: list[tuple[str, dict[str, str], str]]) -> None:
        prop_map: dict[str, tuple[dict[str, str], str]] = {}
        for name, params, val in props:
            # Keep first occurrence (e.g. primary DTSTART/SUMMARY)
            if name not in prop_map:
                prop_map[name] = (params, val)

        if "DTSTART" not in prop_map or "SUMMARY" not in prop_map:
            result.skipped_events += 1
            return

        dt_params, dt_val = prop_map["DTSTART"]
        parsed_dt = _parse_ics_datetime(dt_val, dt_params, tz_offset_minutes=tz_offset_minutes)
        if not parsed_dt:
            result.skipped_events += 1
            return
        due_date, due_time = parsed_dt

        _, raw_summary = prop_map["SUMMARY"]
        summary = unescape_ics_text(raw_summary).strip()
        if not summary:
            result.skipped_events += 1
            return

        raw_desc = prop_map["DESCRIPTION"][1] if "DESCRIPTION" in prop_map else ""
        description = unescape_ics_text(raw_desc).strip()[:1000] or None

        raw_loc = prop_map["LOCATION"][1] if "LOCATION" in prop_map else ""
        location = unescape_ics_text(raw_loc).strip()[:160] or None

        raw_url = prop_map["URL"][1].strip() if "URL" in prop_map else ""
        event_url = (raw_url if raw_url.startswith(("http://", "https://")) else source_url) or None

        raw_cat = prop_map["CATEGORIES"][1] if "CATEGORIES" in prop_map else None
        categories = unescape_ics_text(raw_cat) if raw_cat else None

        course_code, course_name, clean_title = extract_course_and_title(summary, categories)
        ev_type = classify_event_type(clean_title, description)
        if skip_lectures and ev_type == "lecture":
            result.skipped_events += 1
            return

        event = ExtractedEvent(
            title=clean_title,
            event_type=ev_type,
            due_date=due_date,
            due_time=due_time,
            location=location,
            description=description,
            source_url=event_url,
            confidence="high",
        )

        group = courses_by_code.get(course_code)
        if group is None:
            group = ParsedIcsCourse(course_code=course_code, course_name=course_name)
            courses_by_code[course_code] = group
        group.events.append(event)
        result.total_events += 1

    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            current_props = []
            continue
        if upper == "END:VEVENT":
            if in_event:
                finalize_event(current_props)
            in_event = False
            current_props = []
            continue
        if in_event:
            parsed = _split_property(line)
            if parsed:
                current_props.append(parsed)

    result.courses = sorted(courses_by_code.values(), key=lambda c: c.course_code)
    if result.total_events == 0:
        result.warnings.append("No importable calendar events found in the .ics feed.")
    return result


async def fetch_and_parse_ics_url(
    raw_url: str,
    settings: Settings,
    tz_offset_minutes: int | None = None,
    skip_lectures: bool = False,
) -> tuple[str, ParsedIcsResult]:
    """Safely fetch a Canvas/iCal feed URL (https:// or webcal://) and parse it."""
    normalized_url = normalize_feed_url(raw_url)
    headers = {"User-Agent": settings.scraper_user_agent}
    timeout = httpx.Timeout(settings.scraper_timeout_seconds)

    async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
        final_url, _content_type, body = await _fetch_single_url(
            client,
            normalized_url,
            max_bytes=settings.scraper_max_file_bytes,
        )

    decoded = body.decode("utf-8", errors="replace")
    parsed = parse_ics_content(
        decoded,
        source_url=final_url,
        tz_offset_minutes=tz_offset_minutes,
        skip_lectures=skip_lectures,
    )
    return final_url, parsed
