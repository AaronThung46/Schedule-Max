"""LLM-powered structured event extraction (Gemini & OpenAI-compatible APIs)."""

from __future__ import annotations

import json
import re
from datetime import date

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.schemas import ExtractedEvent, ExtractionBatch
from app.scraper import FetchedDocument

SYSTEM_PROMPT = """You are an expert academic schedule parser.
Your job is to extract every concrete, dated academic event (exams, midterms, finals,
homeworks, problem sets, quizzes, projects, papers, labs, presentations, deadlines)
from messy professor websites, HTML tables, and PDF syllabi.

Return STRICT JSON matching this exact shape (no markdown fences, no commentary):
{
  "course_code_hint": "string or null (e.g. 'CS 320')",
  "course_name_hint": "string or null",
  "professor_hint": "string or null",
  "events": [
    {
      "title": "Concise event title, e.g. 'HW 4: Dynamic Programming'",
      "event_type": "exam | hw | quiz | project | lecture | other",
      "due_date": "YYYY-MM-DD",
      "due_time": "HH:MM in 24-hour format or null",
      "end_date": "YYYY-MM-DD or null",
      "location": "Room/platform or null",
      "weight": "Grade weight like '20%' or null",
      "description": "Brief helpful details (topics, submission notes) or null",
      "source_url": "The exact source URL where this event was found, or null",
      "confidence": "high | medium | low"
    }
  ]
}

Rules:
- Only include items that have a specific calendar date (resolve 'Oct 14', 'Nov 2', etc. using the academic term year present in the document, or the reference date if omitted).
- Skip generic routine rows like 'Course overview' or 'No class' unless they are major deadlines; prefer exams, homeworks, quizzes, projects, labs, and papers.
- Do NOT invent dates. If a date is genuinely ambiguous, set confidence to 'low' or omit if no date exists.
- Classify clearly: midterms/finals/tests -> 'exam'; homework/pset/lab report/problem set -> 'hw'; quiz/reading check -> 'quiz'; paper/essay/project/poster/presentation -> 'project'.
- Keep titles concise and clean (under 80 characters).
- Deduplicate events mentioned on multiple pages.
"""

MAX_TOTAL_CHARS = 85_000


def _build_user_prompt(
    documents: list[FetchedDocument],
    course_code: str | None = None,
    course_name: str | None = None,
) -> str:
    today = date.today().isoformat()
    header = [
        f"Reference today's date: {today}",
        f"Known course code: {course_code or 'unknown'}",
        f"Known course name: {course_name or 'unknown'}",
        "",
        "Extract all dated academic events from the following source documents:",
    ]

    per_doc_limit = max(6_000, MAX_TOTAL_CHARS // max(1, len(documents)))
    sections: list[str] = []
    used = 0
    for idx, doc in enumerate(documents, start=1):
        label = doc.url or doc.filename or f"Document {idx}"
        content = doc.content[:per_doc_limit]
        if used + len(content) > MAX_TOTAL_CHARS:
            remaining = MAX_TOTAL_CHARS - used
            if remaining <= 1000:
                break
            content = content[:remaining]
        used += len(content)
        sections.append(
            f"\n=== SOURCE {idx}: {doc.title} ===\nURL: {label}\n\n{content}\n"
        )

    return "\n".join(header) + "\n".join(sections)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return text


def _parse_batch_safely(raw_json: str, default_url: str | None = None) -> tuple[ExtractionBatch, list[str]]:
    """Parse LLM JSON leniently so one malformed event doesn't drop the whole batch."""
    warnings: list[str] = []
    cleaned = _strip_json_fences(raw_json)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        # Attempt to extract the outermost JSON object
        brace_match = re.search(r"\{[\s\S]*\}", cleaned)
        if not brace_match:
            raise ValueError(f"LLM did not return valid JSON: {exc}") from exc
        data = json.loads(brace_match.group(0))

    raw_events = data.get("events", []) if isinstance(data, dict) else []
    valid_events: list[ExtractedEvent] = []
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        if not item.get("source_url") and default_url:
            item["source_url"] = default_url
        try:
            valid_events.append(ExtractedEvent.model_validate(item))
        except ValidationError:
            warnings.append(f"Skipped invalid extracted item: {item.get('title', 'untitled')}")

    batch = ExtractionBatch(
        course_code_hint=data.get("course_code_hint") if isinstance(data, dict) else None,
        course_name_hint=data.get("course_name_hint") if isinstance(data, dict) else None,
        professor_hint=data.get("professor_hint") if isinstance(data, dict) else None,
        events=valid_events,
    )
    return batch, warnings


class LLMExtractor:
    """Calls Gemini or an OpenAI-compatible API to extract structured schedule events."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def provider(self) -> str | None:
        return self.settings.active_llm_provider()

    @property
    def model_name(self) -> str | None:
        if self.provider == "gemini":
            return self.settings.gemini_model
        if self.provider == "openai":
            return self.settings.openai_model
        return None

    async def extract(
        self,
        documents: list[FetchedDocument],
        course_code: str | None = None,
        course_name: str | None = None,
    ) -> tuple[ExtractionBatch, str | None, list[str]]:
        """Extract events from fetched documents. Returns (batch, provider_used, warnings)."""
        if not documents:
            return ExtractionBatch(), None, ["No readable documents to extract events from."]

        provider = self.provider
        if not provider:
            return (
                ExtractionBatch(),
                None,
                [
                    "No LLM API key configured. Add GEMINI_API_KEY or OPENAI_API_KEY to your .env file "
                    "to enable automatic date extraction from websites and PDFs."
                ],
            )

        user_prompt = _build_user_prompt(documents, course_code=course_code, course_name=course_name)
        default_url = documents[0].url

        if provider == "gemini":
            raw_json = await self._call_gemini(user_prompt)
        else:
            raw_json = await self._call_openai_compatible(user_prompt)

        batch, warnings = _parse_batch_safely(raw_json, default_url=default_url)
        return batch, provider, warnings

    async def _call_gemini(self, user_prompt: str) -> str:
        api_key = self.settings.gemini_api_key.strip()
        model = self.settings.gemini_model.strip()
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:300]}")
            body = resp.json()

        try:
            return body["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Unexpected Gemini response format: {exc}") from exc

    async def _call_openai_compatible(self, user_prompt: str) -> str:
        api_key = self.settings.openai_api_key.strip()
        base_url = self.settings.openai_base_url.rstrip("/")
        model = self.settings.openai_model.strip()
        url = f"{base_url}/chat/completions"

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"OpenAI-compatible API error ({resp.status_code}): {resp.text[:300]}")
            body = resp.json()

        try:
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Unexpected OpenAI-compatible response format: {exc}") from exc
