"""LLM-powered structured event extraction (Gemini & OpenAI-compatible APIs)."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date

from dataclasses import dataclass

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
- Escape double quotes inside JSON string values (or write `8.5x11 in` instead of `8.5x11"`), and output plain URLs rather than Markdown links.
- Deduplicate events mentioned on multiple pages.
"""

MAX_TOTAL_CHARS = 85_000
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_RETRIES_PER_MODEL = 2


class UpstreamTrafficError(RuntimeError):
    """Raised when primary and fallback AI models fail due to high API traffic (503/429)."""

    def __init__(self, message: str, tried_models: list[str] | None = None) -> None:
        super().__init__(message)
        self.tried_models = tried_models or []

GEMINI_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "course_code_hint": {"type": "STRING", "nullable": True},
        "course_name_hint": {"type": "STRING", "nullable": True},
        "professor_hint": {"type": "STRING", "nullable": True},
        "events": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "event_type": {
                        "type": "STRING",
                        "enum": ["exam", "hw", "quiz", "project", "lecture", "other"],
                    },
                    "due_date": {"type": "STRING"},
                    "due_time": {"type": "STRING", "nullable": True},
                    "end_date": {"type": "STRING", "nullable": True},
                    "location": {"type": "STRING", "nullable": True},
                    "weight": {"type": "STRING", "nullable": True},
                    "description": {"type": "STRING", "nullable": True},
                    "source_url": {"type": "STRING", "nullable": True},
                    "confidence": {"type": "STRING", "enum": ["high", "medium", "low"]},
                },
                "required": ["title", "event_type", "due_date", "confidence"],
            },
        },
    },
    "required": ["events"],
}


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


def _remove_trailing_commas(text: str) -> str:
    """Remove trailing commas before closing braces/brackets."""
    return re.sub(r",\s*([}\]])", r"\1", text)


def _repair_unescaped_quotes(text: str) -> str:
    """Escape stray double quotes inside JSON string values (e.g. `8.5x11\"`)."""
    out: list[str] = []
    in_string = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and in_string and i + 1 < n:
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        if ch == '"':
            if not in_string:
                in_string = True
                out.append(ch)
            else:
                # Look ahead to next non-whitespace char: if it's a valid JSON string
                # terminator (:, ,, }, ]), close the string; otherwise escape the quote.
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                if j >= n or text[j] in (":", ",", "}", "]"):
                    in_string = False
                    out.append(ch)
                else:
                    out.append('\\"')
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _salvage_event_objects(text: str) -> tuple[list[dict], dict[str, str | None]]:
    """Salvage complete event JSON objects from partially malformed/truncated output."""
    hints: dict[str, str | None] = {
        "course_code_hint": None,
        "course_name_hint": None,
        "professor_hint": None,
    }
    for key in hints:
        match = re.search(rf'"{key}"\s*:\s*"([^"]*)"', text)
        if match:
            hints[key] = match.group(1)

    events_idx = text.find('"events"')
    search_text = text[events_idx:] if events_idx != -1 else text
    decoder = json.JSONDecoder()
    salvaged: list[dict] = []
    pos = 0
    while True:
        start = search_text.find("{", pos)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(search_text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(obj, dict) and "title" in obj and "due_date" in obj:
            salvaged.append(obj)
            pos = end
        else:
            pos = start + 1
    return salvaged, hints


def _parse_batch_safely(raw_json: str, default_url: str | None = None) -> tuple[ExtractionBatch, list[str]]:
    """Parse LLM JSON leniently so malformed output or one bad item doesn't crash ingestion."""
    warnings: list[str] = []
    cleaned = _strip_json_fences(raw_json)
    data: dict | None = None
    last_error: json.JSONDecodeError | None = None

    candidates = [
        cleaned,
        _remove_trailing_commas(cleaned),
        _remove_trailing_commas(_repair_unescaped_quotes(cleaned)),
    ]
    brace_match = re.search(r"\{[\s\S]*\}", cleaned)
    if brace_match:
        inner = brace_match.group(0)
        candidates.extend(
            [
                inner,
                _remove_trailing_commas(inner),
                _remove_trailing_commas(_repair_unescaped_quotes(inner)),
            ]
        )

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                data = parsed
                break
        except json.JSONDecodeError as exc:
            last_error = exc

    if data is None:
        salvaged, hints = _salvage_event_objects(_remove_trailing_commas(cleaned))
        if salvaged:
            warnings.append(
                f"Model returned partially malformed JSON; recovered {len(salvaged)} event(s)."
            )
            data = {**hints, "events": salvaged}
        else:
            raise ValueError(
                f"LLM returned invalid JSON and no events could be recovered: {last_error}"
            )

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


def build_standalone_prompt(
    documents: list[FetchedDocument],
    course_code: str | None = None,
    course_name: str | None = None,
) -> str:
    """Build a self-contained prompt users can copy into ChatGPT, Gemini, or Claude."""
    user_prompt = _build_user_prompt(documents, course_code=course_code, course_name=course_name)
    return f"{SYSTEM_PROMPT.strip()}\n\n{user_prompt}"


@dataclass(frozen=True)
class LLMOverride:
    """Per-request BYOK credentials supplied via HTTP headers (never persisted or logged)."""

    provider: str  # "gemini" | "openai" | "anthropic"
    api_key: str
    model: str | None = None
    fallback_model: str | None = None
    base_url: str | None = None


def _build_model_chain(primary: str, fallback: str | None) -> list[str]:
    models: list[str] = []
    for m in (primary, fallback or ""):
        cleaned = m.strip()
        if cleaned and cleaned not in models:
            models.append(cleaned)
    return models


class LLMExtractor:
    """Calls Gemini, OpenAI-compatible, or Anthropic APIs with automatic fallback models."""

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
        if self.provider == "anthropic":
            return self.settings.anthropic_model
        return None

    @property
    def fallback_model_name(self) -> str | None:
        if self.provider == "gemini":
            return self.settings.gemini_fallback_model or None
        if self.provider == "openai":
            return self.settings.openai_fallback_model or None
        if self.provider == "anthropic":
            return self.settings.anthropic_fallback_model or None
        return None

    def model_chain(self) -> list[str]:
        if not self.model_name:
            return []
        return _build_model_chain(self.model_name, self.fallback_model_name)

    def with_override(self, override: LLMOverride | None) -> LLMExtractor:
        """Return a request-scoped extractor using BYOK headers if provided."""
        if override is None:
            return self
        provider = override.provider.strip().lower()
        api_key = override.api_key.strip()
        if not api_key:
            return self
        if provider == "gemini":
            scoped = self.settings.model_copy(
                update={
                    "llm_provider": "gemini",
                    "gemini_api_key": api_key,
                    "gemini_model": (override.model or self.settings.gemini_model).strip(),
                    "gemini_fallback_model": (
                        override.fallback_model
                        if override.fallback_model is not None
                        else self.settings.gemini_fallback_model
                    ).strip(),
                }
            )
            return LLMExtractor(scoped)
        if provider == "openai":
            scoped = self.settings.model_copy(
                update={
                    "llm_provider": "openai",
                    "openai_api_key": api_key,
                    "openai_base_url": (override.base_url or self.settings.openai_base_url).strip(),
                    "openai_model": (override.model or self.settings.openai_model).strip(),
                    "openai_fallback_model": (
                        override.fallback_model
                        if override.fallback_model is not None
                        else self.settings.openai_fallback_model
                    ).strip(),
                }
            )
            return LLMExtractor(scoped)
        if provider == "anthropic":
            scoped = self.settings.model_copy(
                update={
                    "llm_provider": "anthropic",
                    "anthropic_api_key": api_key,
                    "anthropic_model": (override.model or self.settings.anthropic_model).strip(),
                    "anthropic_fallback_model": (
                        override.fallback_model
                        if override.fallback_model is not None
                        else self.settings.anthropic_fallback_model
                    ).strip(),
                }
            )
            return LLMExtractor(scoped)
        raise ValueError(f"Unsupported LLM provider: {override.provider}")

    async def test_connection(self) -> tuple[str, str]:
        """Run a minimal ping against the active LLM provider (primary → fallback)."""
        provider = self.provider
        if not provider:
            raise ValueError("No API key provided or configured.")
        models = self.model_chain()
        last_traffic_err: UpstreamTrafficError | None = None

        for model in models:
            try:
                if provider == "gemini":
                    api_key = self.settings.gemini_api_key.strip()
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{model}:generateContent?key={api_key}"
                    )
                    payload = {
                        "contents": [{"role": "user", "parts": [{"text": 'Reply with {"ok": true}'}]}],
                        "generationConfig": {
                            "temperature": 0.0,
                            "maxOutputTokens": 16,
                            "responseMimeType": "application/json",
                        },
                    }
                    await self._post_with_retry(url, payload, provider_label=f"Gemini ({model})")
                    return provider, model

                if provider == "anthropic":
                    api_key = self.settings.anthropic_api_key.strip()
                    headers = {
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    }
                    payload = {
                        "model": model,
                        "max_tokens": 16,
                        "temperature": 0.0,
                        "messages": [{"role": "user", "content": "Reply with OK"}],
                    }
                    await self._post_with_retry(
                        "https://api.anthropic.com/v1/messages",
                        payload,
                        headers=headers,
                        provider_label=f"Anthropic ({model})",
                    )
                    return provider, model

                api_key = self.settings.openai_api_key.strip()
                base_url = self.settings.openai_base_url.rstrip("/")
                url = f"{base_url}/chat/completions"
                headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                payload = {
                    "model": model,
                    "temperature": 0.0,
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                }
                await self._post_with_retry(
                    url, payload, headers=headers, provider_label=f"OpenAI-compatible ({model})"
                )
                return provider, model
            except UpstreamTrafficError as exc:
                last_traffic_err = exc
                continue

        tried = " → ".join(models)
        raise UpstreamTrafficError(
            f"The AI API is experiencing high traffic (503/429). Tried: {tried}. "
            "Please wait a moment and click Retry.",
            tried_models=models,
        ) from last_traffic_err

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
                    "No AI API key set. Click Settings (top right) to add your own key, "
                    "or use the AI Prompt tab to copy/paste with ChatGPT, Gemini, or Claude."
                ],
            )

        user_prompt = _build_user_prompt(documents, course_code=course_code, course_name=course_name)
        default_url = documents[0].url
        models = self.model_chain()
        last_traffic_err: UpstreamTrafficError | None = None

        for idx, model in enumerate(models):
            extra_warnings: list[str] = []
            try:
                if provider == "gemini":
                    raw_json, extra_warnings = await self._call_gemini(user_prompt, model=model)
                elif provider == "anthropic":
                    raw_json = await self._call_anthropic(user_prompt, model=model)
                else:
                    raw_json = await self._call_openai_compatible(user_prompt, model=model)
            except UpstreamTrafficError as exc:
                last_traffic_err = exc
                continue

            if idx > 0:
                extra_warnings.insert(
                    0,
                    f"Primary model '{models[0]}' was busy (high API traffic / 503); "
                    f"used fallback '{model}'.",
                )
            batch, warnings = _parse_batch_safely(raw_json, default_url=default_url)
            return batch, provider, extra_warnings + warnings

        tried = " → ".join(models)
        raise UpstreamTrafficError(
            f"The AI API is currently experiencing high traffic (503/429). "
            f"Tried: {tried}. Please wait a moment and click Retry.",
            tried_models=models,
        ) from last_traffic_err

    async def _post_with_retry(
        self,
        url: str,
        payload: dict,
        headers: dict[str, str] | None = None,
        provider_label: str = "LLM",
    ) -> dict:
        last_err: str = ""
        async with httpx.AsyncClient(timeout=90.0) as client:
            for attempt in range(1, MAX_RETRIES_PER_MODEL + 1):
                try:
                    resp = await client.post(url, json=payload, headers=headers)
                except httpx.RequestError as exc:
                    last_err = f"{provider_label} network error: {exc}"
                    if attempt < MAX_RETRIES_PER_MODEL:
                        await asyncio.sleep(1.5 * attempt)
                        continue
                    raise UpstreamTrafficError(last_err) from exc

                if resp.status_code in RETRYABLE_STATUS_CODES:
                    last_err = f"{provider_label} API error ({resp.status_code}): {resp.text[:300]}"
                    if attempt < MAX_RETRIES_PER_MODEL:
                        await asyncio.sleep(1.5 * attempt)
                        continue
                    raise UpstreamTrafficError(last_err)

                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"{provider_label} API error ({resp.status_code}): {resp.text[:300]}"
                    )
                return resp.json()

        raise UpstreamTrafficError(last_err or f"{provider_label} request failed after retries.")

    async def _call_gemini(self, user_prompt: str, model: str | None = None) -> tuple[str, list[str]]:
        api_key = self.settings.gemini_api_key.strip()
        chosen_model = (model or self.settings.gemini_model).strip()
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{chosen_model}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 8192,
                "responseMimeType": "application/json",
                "responseSchema": GEMINI_RESPONSE_SCHEMA,
            },
        }
        body = await self._post_with_retry(url, payload, provider_label=f"Gemini ({chosen_model})")

        warnings: list[str] = []
        try:
            candidate = body["candidates"][0]
            if candidate.get("finishReason") == "MAX_TOKENS":
                warnings.append(
                    "Gemini hit the output token limit; some events may have been truncated."
                )
            text = candidate["content"]["parts"][0]["text"]
            return text, warnings
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Unexpected Gemini response format: {exc}") from exc

    async def _call_anthropic(self, user_prompt: str, model: str | None = None) -> str:
        api_key = self.settings.anthropic_api_key.strip()
        chosen_model = (model or self.settings.anthropic_model).strip()
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": chosen_model,
            "max_tokens": 8192,
            "temperature": 0.1,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        body = await self._post_with_retry(
            "https://api.anthropic.com/v1/messages",
            payload,
            headers=headers,
            provider_label=f"Anthropic ({chosen_model})",
        )
        try:
            parts = body["content"]
            return "".join(p.get("text", "") for p in parts if p.get("type") == "text")
        except (KeyError, TypeError) as exc:
            raise RuntimeError(f"Unexpected Anthropic response format: {exc}") from exc

    async def _call_openai_compatible(self, user_prompt: str, model: str | None = None) -> str:
        api_key = self.settings.openai_api_key.strip()
        base_url = self.settings.openai_base_url.rstrip("/")
        chosen_model = (model or self.settings.openai_model).strip()
        url = f"{base_url}/chat/completions"

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": chosen_model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        body = await self._post_with_retry(
            url, payload, headers=headers, provider_label=f"OpenAI-compatible ({chosen_model})"
        )

        try:
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Unexpected OpenAI-compatible response format: {exc}") from exc
