# Schedule Max

Consolidate exams, homework, quizzes, and projects from different professor websites and syllabus PDFs into one unified calendar and agenda.

## Features
- **Consolidated Calendar & Agenda (`3.A`)** — Month, Week, and Agenda views with dark green theme, dark/light mode, course color-coding, event-type filters, live search, and event detail drawer.
- **Professor URL Scraper & PDF Upload (`2.A` + `4.A`)** — SSRF-safe HTML/PDF fetching, table-to-Markdown cleanup, depth-1 discovery of linked syllabus/schedule pages & PDFs, and syllabus PDF upload (up to 10 MB).
- **Pluggable LLM Extraction + BYOK** — Users can enter their own key right in the **Settings** modal (stored only in browser `localStorage`, sent per request via `X-LLM-*` headers for Gemini, OpenAI, Groq, OpenRouter, or custom OpenAI-compatible APIs) with a **Test Key** button. Local `.env` keys still work automatically as fallback.
- **Zero-Key `AI Prompt` Mode** — Scrape any URL or PDF into a clean copy-paste prompt for ChatGPT/Gemini/Claude's free web chat, then paste the JSON reply straight onto the calendar.
- **`.ics` Calendar Export (`3.B`)** — RFC 5545 export for Google, Apple, and Outlook Calendar (full filtered calendar, per-course, or single-event downloads).
- **Review & Edit Workflow (`3.C`)** — Dedicated **Review** tab for low/medium-confidence scraped dates with Approve, Approve All, inline Edit, Dismiss, and Restore.
- **Re-check & Change Detection (`3.D`)** — One-click per-course or global source re-checks with content-hash gating (skips unchanged pages to save API quota), moved-deadline detection, change history log, and optional `AUTO_RECHECK_HOURS` background polling.

## Quick Start

1. Install dependencies:
   ```powershell
   uv sync
   ```
2. *(Optional)* Copy `.env.example` to `.env` and add your API key:
   ```powershell
   copy .env.example .env
   ```
   Set either `GEMINI_API_KEY` (recommended) or `OPENAI_API_KEY`.
3. Run the web server:
   ```powershell
   uv run uvicorn app.main:app --reload
   ```
4. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

## Running Tests
```powershell
uv run pytest
```
