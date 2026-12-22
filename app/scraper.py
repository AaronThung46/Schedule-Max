"""HTML/PDF fetching, safe URL validation, shallow crawling, and Markdown conversion."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse, urldefrag

import httpx
from bs4 import BeautifulSoup, Tag
from pypdf import PdfReader

from app.config import Settings

NOISE_LINK_PATTERNS = (
    r"[-_/](?:sol|soln|solution|solutions|ans|answer|answers|key|rubric)\b",
    r"\b(?:solutions?|answer\s+key|rubric|practice\s+exam|sample\s+exam|old\s+exam)\b",
    r"[-_/](?:slides?|lec|lecture|reading|notes|handout)\d*[-_./]",
    r"\b(?:lecture\s+slides|reading\s+list)\b",
)

HIGH_VALUE_KEYWORDS = (
    "syllabus",
    "schedule",
    "calendar",
    "outline",
    "dates",
    "deadline",
    "timeline",
    "grading",
    "course info",
)

RELEVANT_LINK_KEYWORDS = (
    *HIGH_VALUE_KEYWORDS,
    "homework",
    "hw",
    "assignment",
    "pset",
    "problem set",
    "exam",
    "midterm",
    "final",
    "quiz",
    "project",
    "lab",
)

IGNORED_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".zip",
    ".tar",
    ".gz",
    ".mp4",
    ".mp3",
    ".wav",
    ".pptx",
    ".woff",
    ".woff2",
)


@dataclass
class FetchedDocument:
    source_type: str  # "url" | "pdf"
    url: str | None
    filename: str | None
    title: str
    content: str
    content_hash: str
    is_pdf: bool = False


@dataclass
class CrawlResult:
    documents: list[FetchedDocument] = field(default_factory=list)
    discovered_urls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pages_fetched: int = 0
    pdfs_parsed: int = 0


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:32]


def _is_blocked_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_safe_url(raw_url: str) -> str:
    """Validate that a URL is public HTTP/HTTPS (basic SSRF protection)."""
    url = raw_url.strip()
    if not url:
        raise ValueError("URL cannot be empty.")
    if not re.match(r"^https?://", url, flags=re.IGNORECASE):
        url = f"https://{url}"

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme}")
    if not parsed.hostname:
        raise ValueError(f"Invalid URL hostname: {url}")

    hostname = parsed.hostname.lower()
    if hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        raise ValueError(f"Blocked local hostname: {hostname}")

    # Direct IP literal check
    try:
        if _is_blocked_ip(hostname):
            raise ValueError(f"Blocked non-public IP address: {hostname}")
        return url
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise

    # DNS resolution check
    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or 80, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{hostname}': {exc}") from exc

    for entry in addr_info:
        ip_str = entry[4][0]
        if _is_blocked_ip(ip_str):
            raise ValueError(f"Blocked URL resolving to private/local IP ({ip_str}).")

    clean_url, _ = urldefrag(url)
    return clean_url


def extract_pdf_text(pdf_bytes: bytes, max_pages: int = 60) -> str:
    """Extract readable text from PDF bytes using pypdf."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ValueError("PDF is password-protected and cannot be read.") from exc

    chunks: list[str] = []
    for idx, page in enumerate(reader.pages[:max_pages], start=1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception:
            page_text = ""
        if page_text:
            chunks.append(f"--- Page {idx} ---\n{page_text}")

    text = "\n\n".join(chunks).strip()
    if not text:
        raise ValueError("No selectable text found in PDF (it may be a scanned image).")
    return text


def _table_to_markdown(table: Tag) -> str:
    """Convert an HTML <table> into clean Markdown so date columns stay aligned."""
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        row_text = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)).replace("|", "/") for c in cells]
        if any(row_text):
            rows.append(row_text)

    if not rows:
        return ""

    max_cols = max(len(r) for r in rows)
    normalized = [r + [""] * (max_cols - len(r)) for r in rows]
    lines = ["| " + " | ".join(normalized[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * max_cols) + " |")
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n" + "\n".join(lines) + "\n"


def html_to_clean_markdown(html: str) -> tuple[str, str]:
    """Convert messy professor HTML into clean Markdown while preserving tables."""
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""

    for tag in soup(["script", "style", "noscript", "svg", "iframe", "form", "button"]):
        tag.decompose()

    # Replace tables with Markdown blocks first so we preserve row/column alignment.
    for table in soup.find_all("table"):
        md_table = _table_to_markdown(table)
        placeholder = soup.new_tag("pre")
        placeholder.string = md_table
        table.replace_with(placeholder)

    lines: list[str] = []
    body = soup.body or soup
    for el in body.descendants:
        if not isinstance(el, Tag):
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if text:
                prefix = "#" * int(el.name[1])
                lines.append(f"\n{prefix} {text}\n")
        elif el.name == "pre":
            text = el.get_text("\n", strip=False).strip()
            if text:
                lines.append(f"\n{text}\n")
        elif el.name == "li":
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if text:
                lines.append(f"- {text}")
        elif el.name in ("p", "div"):
            # Only emit leaf-like blocks to avoid duplicating nested containers
            if el.find(["p", "div", "table", "pre", "ul", "ol", "h1", "h2", "h3", "h4"]):
                continue
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if text and len(text) > 1:
                lines.append(text)

    if not lines:
        raw_text = body.get_text("\n", strip=True)
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    # Deduplicate consecutive identical lines & tighten whitespace
    cleaned: list[str] = []
    for line in lines:
        if cleaned and cleaned[-1] == line:
            continue
        cleaned.append(line)

    markdown = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip()
    return title, markdown


def discover_relevant_links(html: str, base_url: str, max_links: int = 6) -> list[str]:
    """Discover likely syllabus/schedule/homework sub-pages and PDFs linked from a page."""
    if max_links <= 0:
        return []

    soup = BeautifulSoup(html, "lxml")
    base_parsed = urlparse(base_url)
    base_host = (base_parsed.hostname or "").lower()

    candidates: list[tuple[int, str]] = []
    seen: set[str] = {urldefrag(base_url)[0]}

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        abs_url, _ = urldefrag(urljoin(base_url, href))
        parsed = urlparse(abs_url)
        if parsed.scheme.lower() not in ("http", "https"):
            continue
        if abs_url in seen:
            continue

        path_lower = parsed.path.lower()
        if any(path_lower.endswith(ext) for ext in IGNORED_EXTENSIONS):
            continue

        link_text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).lower()
        combined = f"{path_lower} {parsed.query.lower()} {link_text}"
        is_pdf = path_lower.endswith(".pdf")
        same_host = (parsed.hostname or "").lower() == base_host

        # Skip solution sheets, answer keys, lecture slides, and practice exams
        if any(re.search(pat, combined) for pat in NOISE_LINK_PATTERNS):
            continue

        score = 0
        has_high_value = False
        for kw in RELEVANT_LINK_KEYWORDS:
            if kw in combined:
                if kw in HIGH_VALUE_KEYWORDS or kw in ("exam", "final"):
                    score += 4 if kw in HIGH_VALUE_KEYWORDS else 3
                    if kw in HIGH_VALUE_KEYWORDS:
                        has_high_value = True
                else:
                    score += 1
        # Only boost PDFs that actually look like a syllabus/schedule/calendar
        if is_pdf and has_high_value:
            score += 4
        elif is_pdf and score >= 1:
            score += 1
        if same_host:
            score += 1

        # Require keyword match (PDF alone is not enough)
        if score >= 3 and (same_host or (is_pdf and has_high_value)):
            seen.add(abs_url)
            candidates.append((score, abs_url))

    candidates.sort(key=lambda item: (-item[0], len(item[1])))
    return [url for _, url in candidates[:max_links]]


async def _fetch_single_url(
    client: httpx.AsyncClient,
    url: str,
    max_bytes: int,
) -> tuple[str, str, bytes]:
    """Fetch URL with redirect safety validation. Returns (final_url, content_type, body)."""
    current_url = validate_safe_url(url)
    for _ in range(5):
        async with client.stream("GET", current_url, follow_redirects=False) as resp:
            if resp.is_redirect and resp.headers.get("location"):
                next_url = urljoin(current_url, resp.headers["location"])
                current_url = validate_safe_url(next_url)
                continue
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "").lower()

            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Response exceeded {max_bytes // (1024 * 1024)} MB limit.")
                chunks.append(chunk)
            return current_url, content_type, b"".join(chunks)

    raise ValueError("Too many redirects while fetching URL.")


async def crawl_course_urls(
    seed_urls: list[str],
    follow_links: bool,
    max_linked_pages: int,
    settings: Settings,
) -> CrawlResult:
    """Fetch seed URLs and optionally crawl relevant linked sub-pages and PDFs."""
    result = CrawlResult()
    visited: set[str] = set()
    to_visit: list[tuple[str, bool]] = [(u.strip(), True) for u in seed_urls if u.strip()]
    linked_budget = max(0, min(max_linked_pages, settings.scraper_max_linked_pages))
    linked_used = 0

    headers = {"User-Agent": settings.scraper_user_agent}
    timeout = httpx.Timeout(settings.scraper_timeout_seconds)

    async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
        while to_visit:
            raw_url, is_seed = to_visit.pop(0)
            try:
                safe_url = validate_safe_url(raw_url)
            except ValueError as exc:
                result.warnings.append(f"Skipped URL '{raw_url}': {exc}")
                continue

            if safe_url in visited:
                continue
            visited.add(safe_url)

            try:
                final_url, content_type, body = await _fetch_single_url(
                    client,
                    safe_url,
                    max_bytes=settings.scraper_max_file_bytes,
                )
            except Exception as exc:
                result.warnings.append(f"Failed to fetch '{safe_url}': {exc}")
                continue

            is_pdf = (
                "application/pdf" in content_type
                or urlparse(final_url).path.lower().endswith(".pdf")
                or body[:4] == b"%PDF"
            )

            if is_pdf:
                try:
                    text = extract_pdf_text(body)
                except ValueError as exc:
                    result.warnings.append(f"PDF warning for '{final_url}': {exc}")
                    continue
                filename = urlparse(final_url).path.rsplit("/", 1)[-1] or "syllabus.pdf"
                result.documents.append(
                    FetchedDocument(
                        source_type="pdf",
                        url=final_url,
                        filename=filename,
                        title=filename,
                        content=text,
                        content_hash=sha256_text(text),
                        is_pdf=True,
                    )
                )
                result.pdfs_parsed += 1
                continue

            # HTML / plain text page
            decoded = body.decode("utf-8", errors="replace")
            if "text/html" in content_type or "<html" in decoded[:1000].lower():
                page_title, markdown = html_to_clean_markdown(decoded)
                if follow_links and is_seed and linked_used < linked_budget:
                    remaining = linked_budget - linked_used
                    discovered = discover_relevant_links(decoded, final_url, max_links=remaining)
                    for d_url in discovered:
                        if d_url not in visited and linked_used < linked_budget:
                            to_visit.append((d_url, False))
                            result.discovered_urls.append(d_url)
                            linked_used += 1
            else:
                page_title = final_url
                markdown = decoded.strip()

            if markdown:
                result.documents.append(
                    FetchedDocument(
                        source_type="url",
                        url=final_url,
                        filename=None,
                        title=page_title or final_url,
                        content=markdown,
                        content_hash=sha256_text(markdown),
                        is_pdf=False,
                    )
                )
                result.pages_fetched += 1
            else:
                result.warnings.append(f"No readable content found at '{final_url}'.")

    return result
