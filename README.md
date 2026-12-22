# Schedule Sync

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

## Public Deployment (Stateless Browser Mode)
The included `Dockerfile` and `render.yaml` run Schedule Sync with `STORAGE_MODE=browser`:
- Every visitor's courses, events, and BYOK API key stay privately in **their own browser's `localStorage`** (zero shared database, zero login, zero data loss on redeploy).
- A per-IP sliding-window rate limiter (`RATE_LIMIT_PER_MINUTE=20`) protects scraping endpoints.
- **Leave `GEMINI_API_KEY` / `OPENAI_API_KEY` unset** on your host so visitors bring their own key in **Settings** or use the zero-key **AI Prompt** tab.

### Deploy on Render
1. Push this repo to GitHub.
2. Go to [render.com](https://render.com) → **New → Blueprint** and select your repo (it automatically picks up `render.yaml` + `Dockerfile`).
3. Click **Apply** and share the generated HTTPS URL!

*(The same `Dockerfile` also deploys cleanly on Railway, Fly.io, or Google Cloud Run.)*
