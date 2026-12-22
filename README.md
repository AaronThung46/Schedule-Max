# Schedule Max

Consolidate exams, homework, quizzes, and projects from different professor websites and syllabus PDFs into one unified calendar and agenda.

## Features (v1 — Focus A: Consolidated Calendar + Agenda)
- **Month, Week, and Agenda views** with course color-coding, event-type filters, search, dark mode, and event detail drawer.
- **Professor URL scraper** with SSRF-safe validation, HTML table-to-Markdown cleanup, and optional depth-1 crawling to linked syllabus/schedule pages and PDFs.
- **Syllabus PDF upload** (up to 10 MB) for locked platforms like Canvas.
- **Pluggable LLM structured extraction** supporting **Gemini** (`GEMINI_API_KEY`) and **OpenAI-compatible** APIs (`OPENAI_API_KEY`, Groq, OpenRouter, Ollama).
- **Demo Term seeder** to preview the calendar immediately before configuring an API key.
- SQLite schema prepped for upcoming phases:
  - **B**: `.ics` calendar export (Google/Apple/Outlook)
  - **C**: Review & edit workflow for low-confidence dates
  - **D**: Automatic re-checking & deadline change detection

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
