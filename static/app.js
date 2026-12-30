/* Schedule Sync — Consolidated Calendar & Agenda Frontend */

const BYOK_STORAGE_KEY = "schedule-max-byok";

const BYOK_PRESETS = {
  gemini: {
    provider: "gemini",
    model: "gemini-3.5-flash-lite",
    fallbackModel: "gemini-3.8-flash",
    baseUrl: "",
    helpHtml:
      'Suggested: <code>gemini-3.5-flash-lite</code> → fallback <code>gemini-3.8-flash</code> (or <code>gemini-helium</code>). Key at <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener noreferrer">aistudio.google.com/apikey</a>',
  },
  openai: {
    provider: "openai",
    model: "gpt-6-luna",
    fallbackModel: "gpt-6.1-terra",
    baseUrl: "https://api.openai.com/v1",
    helpHtml:
      'Suggested: <code>gpt-6-luna</code> → fallback <code>gpt-6.1-terra</code>. Key at <a href="https://platform.openai.com/api-keys" target="_blank" rel="noopener noreferrer">platform.openai.com/api-keys</a>',
  },
  anthropic: {
    provider: "anthropic",
    model: "claude-haiku-5-5",
    fallbackModel: "claude-sonnet-5-6",
    baseUrl: "",
    helpHtml:
      'Suggested: <code>claude-haiku-5-5</code> → fallback <code>claude-sonnet-5-6</code>. Key at <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noopener noreferrer">console.anthropic.com</a>',
  },
  xai: {
    provider: "openai",
    model: "grok-build-0.1",
    fallbackModel: "grok-4.3",
    baseUrl: "https://api.x.ai/v1",
    helpHtml:
      'Suggested: <code>grok-build-0.1</code> → fallback <code>grok-4.3</code> (or <code>grok-4.20</code>). Key at <a href="https://console.x.ai" target="_blank" rel="noopener noreferrer">console.x.ai</a>',
  },
  groq: {
    provider: "openai",
    model: "llama-3.3-70b-versatile",
    fallbackModel: "",
    baseUrl: "https://api.groq.com/openai/v1",
    helpHtml:
      'Get a free key at <a href="https://console.groq.com/keys" target="_blank" rel="noopener noreferrer">console.groq.com/keys</a>',
  },
  openrouter: {
    provider: "openai",
    model: "google/gemini-3.5-flash-lite",
    fallbackModel: "google/gemini-3.8-flash",
    baseUrl: "https://openrouter.ai/api/v1",
    helpHtml:
      'Create a key at <a href="https://openrouter.ai/keys" target="_blank" rel="noopener noreferrer">openrouter.ai/keys</a>',
  },
  custom: {
    provider: "openai",
    model: "",
    fallbackModel: "",
    baseUrl: "",
    helpHtml: "Enter any public OpenAI-compatible <code>/v1</code> base URL, primary model, and optional fallback.",
  },
};

function loadByokConfig() {
  try {
    const raw = localStorage.getItem(BYOK_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && parsed.apiKey && parsed.apiKey.trim()) return parsed;
  } catch {
    // ignore corrupt storage
  }
  return null;
}

function saveByokConfig(cfg) {
  if (!cfg || !cfg.apiKey || !cfg.apiKey.trim()) {
    localStorage.removeItem(BYOK_STORAGE_KEY);
  } else {
    localStorage.setItem(BYOK_STORAGE_KEY, JSON.stringify(cfg));
  }
}

function getByokHeaders(overrideCfg = undefined) {
  const cfg = overrideCfg === undefined ? loadByokConfig() : overrideCfg;
  if (!cfg || !cfg.apiKey || !cfg.apiKey.trim()) return {};
  const headers = {
    "X-LLM-Provider": cfg.provider || "gemini",
    "X-LLM-Api-Key": cfg.apiKey.trim(),
  };
  if (cfg.model && cfg.model.trim()) headers["X-LLM-Model"] = cfg.model.trim();
  if (cfg.fallbackModel !== undefined) {
    headers["X-LLM-Fallback-Model"] = String(cfg.fallbackModel || "").trim();
  }
  if (cfg.provider === "openai" && cfg.baseUrl && cfg.baseUrl.trim()) {
    headers["X-LLM-Base-Url"] = cfg.baseUrl.trim();
  }
  return headers;
}

function isTrafficError(err) {
  if (!err) return false;
  if (err.status === 503 || err.status === 429) return true;
  const msg = String(err.message || "").toLowerCase();
  return msg.includes("503") || msg.includes("429") || msg.includes("high traffic") || msg.includes("overloaded");
}

const state = {
  courses: [],
  events: [],
  dismissedEvents: [],
  changes: [],
  status: null,
  view: "month", // "month" | "week" | "agenda" | "review"
  anchorDate: new Date(),
  visibleCourseIds: new Set(),
  activeTypes: new Set(["exam", "hw", "quiz", "project", "other"]),
  searchQuery: "",
  selectedEvent: null,
  drawerEditing: false,
  bannerDismissed: false,
  lastPromptSourceUrls: [],
  storageMode: "sqlite",
  serverStatus: null,
};

const FIELD_LABELS = {
  due_date: "Date",
  due_time: "Time",
  location: "Location",
  weight: "Weight",
};

const TYPE_LABELS = {
  exam: "Exam",
  hw: "Homework",
  quiz: "Quiz",
  project: "Project",
  lecture: "Lecture",
  other: "Other",
};

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

// ---------------------------------------------------------------------------
// Date & string helpers
// ---------------------------------------------------------------------------

function toISODate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function parseISODate(str) {
  const [y, m, d] = str.split("-").map(Number);
  return new Date(y, m - 1, d);
}

function startOfWeek(d) {
  const copy = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  copy.setDate(copy.getDate() - copy.getDay());
  return copy;
}

function addDays(d, n) {
  const copy = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  copy.setDate(copy.getDate() + n);
  return copy;
}

function formatTime12(time24) {
  if (!time24) return "";
  const [hStr, mStr] = time24.split(":");
  let h = Number(hStr);
  const ampm = h >= 12 ? "PM" : "AM";
  h = h % 12 || 12;
  return `${h}:${mStr} ${ampm}`;
}

function formatReadableDate(iso) {
  const d = parseISODate(iso);
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function formatShortDate(iso) {
  const d = parseISODate(iso);
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function triggerDownload(url, filename = null) {
  const link = document.createElement("a");
  link.href = url;
  if (filename) link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

async function exportIcsEvents({ events, calendarName, filename, sqliteUrl }) {
  if (state.storageMode !== "browser") {
    triggerDownload(sqliteUrl);
    return;
  }
  const resp = await fetch("/api/stateless/export/ics", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ calendar_name: calendarName, filename, events }),
  });
  if (!resp.ok) throw new Error(`Export failed (${resp.status})`);
  const blob = await resp.blob();
  const blobUrl = URL.createObjectURL(blob);
  triggerDownload(blobUrl, filename);
  setTimeout(() => URL.revokeObjectURL(blobUrl), 2000);
}

function buildFilteredExportUrl() {
  const params = new URLSearchParams();
  if (state.courses.length > 0 && state.visibleCourseIds.size < state.courses.length) {
    params.set("course_ids", [...state.visibleCourseIds].join(","));
  }
  const allTypes = ["exam", "hw", "quiz", "project", "other"];
  if (state.activeTypes.size < allTypes.length) {
    const selected = [...state.activeTypes];
    if (selected.includes("other")) selected.push("lecture");
    params.set("event_types", selected.join(","));
  }
  const q = state.searchQuery.trim();
  if (q) params.set("search", q);
  const qs = params.toString();
  return qs ? `/api/export/ics?${qs}` : "/api/export/ics";
}

function showToast(message, kind = "info") {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3600);
}

// ---------------------------------------------------------------------------
// API helpers
// ---------------------------------------------------------------------------

async function rawFetchJson(url, options = {}) {
  const byokHeaders = getByokHeaders();
  const baseHeaders = options.body && !(options.body instanceof FormData)
    ? { "Content-Type": "application/json", ...byokHeaders, ...(options.headers || {}) }
    : { ...byokHeaders, ...(options.headers || {}) };
  const resp = await fetch(url, {
    ...options,
    headers: baseHeaders,
  });
  let data = null;
  const ct = resp.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    data = await resp.json();
  }
  if (!resp.ok) {
    const detail = (data && data.detail) || `Request failed (${resp.status})`;
    const err = new Error(detail);
    err.status = resp.status;
    throw err;
  }
  return data;
}

async function handleBrowserModeApi(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const path = url.split("?")[0];
  const store = window.LocalStore;
  const parseJsonBody = () => (options.body ? JSON.parse(options.body) : {});

  // Courses & events CRUD
  if (path === "/api/courses" && method === "GET") return store.listCourses();
  const delCourse = path.match(/^\/api\/courses\/(\d+)$/);
  if (delCourse && method === "DELETE") return store.deleteCourse(Number(delCourse[1]));

  if (path === "/api/events" && method === "GET") {
    return store.listEvents({ includeDismissed: url.includes("include_dismissed=true") });
  }
  if (path === "/api/events" && method === "POST") return store.createEvent(parseJsonBody());
  if (path === "/api/events/approve-all" && method === "POST") return store.approveAll();

  const evMatch = path.match(/^\/api\/events\/(\d+)$/);
  if (evMatch && method === "PATCH") return store.updateEvent(Number(evMatch[1]), parseJsonBody());
  if (evMatch && method === "DELETE") return store.deleteEvent(Number(evMatch[1]));

  // Changes & reset
  if (path === "/api/changes" && method === "GET") return store.listChanges(50);
  const chMatch = path.match(/^\/api\/changes\/(\d+)$/);
  if (chMatch && method === "DELETE") return store.deleteChange(Number(chMatch[1]));
  if (path === "/api/reset" && method === "DELETE") return store.resetAll();

  // Demo term (fetched from server definition, saved only in browser localStorage)
  if (path === "/api/demo/load" && method === "POST") {
    const demoPayload = await rawFetchJson("/api/stateless/demo");
    return store.applyDemoPayload(demoPayload);
  }

  // Stateless ingestion -> saved into browser localStorage
  if (path === "/api/ingest/urls" && method === "POST") {
    const body = parseJsonBody();
    const res = await rawFetchJson("/api/stateless/ingest/urls", options);
    return store.applyStatelessIngest(body, res);
  }
  if (path === "/api/ingest/batch" && method === "POST") {
    const body = parseJsonBody();
    const res = await rawFetchJson("/api/stateless/ingest/batch", options);
    let coursesCreated = 0;
    let totalEventsAdded = 0;
    const mapped = (res.results || []).map((item) => {
      if (!item.ok || !item.result) {
        return { url: item.url, ok: false, error: item.error || "Unknown error" };
      }
      const applied = store.applyStatelessIngest({ term: body.term || "Current Term" }, item.result);
      coursesCreated++;
      totalEventsAdded += applied.events_added;
      return {
        url: item.url,
        ok: true,
        course: applied.course,
        pages_fetched: applied.pages_fetched,
        pdfs_parsed: applied.pdfs_parsed,
        events_added: applied.events_added,
        events_skipped_duplicate: applied.events_skipped_duplicate,
        warnings: applied.warnings,
      };
    });
    return {
      courses_created: coursesCreated,
      succeeded: res.succeeded,
      failed: res.failed,
      total_events_added: totalEventsAdded,
      results: mapped,
    };
  }
  if (path === "/api/ingest/pdf" && method === "POST") {
    const fd = options.body;
    const meta = {
      course_id: fd.get("course_id") || null,
      course_code: fd.get("course_code") || null,
      course_name: fd.get("course_name") || null,
    };
    const res = await rawFetchJson("/api/stateless/ingest/pdf", options);
    return store.applyStatelessIngest(meta, res);
  }
  if (path === "/api/ingest/json" && method === "POST") {
    const body = parseJsonBody();
    const res = await rawFetchJson("/api/stateless/ingest/json", options);
    return store.applyStatelessIngest(body, res);
  }
  if (path === "/api/ingest/ics-url" && method === "POST") {
    const body = parseJsonBody();
    const preview = await rawFetchJson("/api/stateless/ingest/ics-url", options);
    return store.applyIcsImport(body.term, preview);
  }
  if (path === "/api/ingest/ics-file" && method === "POST") {
    const fd = options.body;
    const term = fd.get("term") || "Current Term";
    const preview = await rawFetchJson("/api/stateless/ingest/ics-file", options);
    return store.applyIcsImport(term, preview);
  }

  // Stateless re-check -> reconciled locally in browser
  const recheckMatch = path.match(/^\/api\/courses\/(\d+)\/recheck$/);
  if (recheckMatch && method === "POST") {
    const cid = Number(recheckMatch[1]);
    const course = store.listCourses().find((c) => c.id === cid);
    if (!course) throw new Error("Course not found.");
    const sources = store.getRecheckableSources(cid);
    if (!sources.length) {
      return {
        course_id: cid,
        course_code: course.code,
        sources_checked: 0,
        sources_unchanged: 0,
        sources_changed: 0,
        events_added: 0,
        events_updated: 0,
        changes_detected: 0,
        warnings: ["No re-checkable URL sources saved for this course."],
      };
    }
    const res = await rawFetchJson("/api/stateless/recheck", {
      method: "POST",
      body: JSON.stringify({ course_code: course.code, course_name: course.name, sources }),
    });
    return store.applyRecheckResult(cid, res);
  }

  if (path === "/api/recheck-all" && method === "POST") {
    const results = [];
    for (const course of store.listCourses()) {
      const sources = store.getRecheckableSources(course.id);
      if (!sources.length) continue;
      try {
        const res = await rawFetchJson("/api/stateless/recheck", {
          method: "POST",
          body: JSON.stringify({ course_code: course.code, course_name: course.name, sources }),
        });
        results.push(store.applyRecheckResult(course.id, res));
      } catch (err) {
        results.push({
          course_id: course.id,
          course_code: course.code,
          sources_checked: 0,
          sources_unchanged: 0,
          sources_changed: 0,
          events_added: 0,
          events_updated: 0,
          changes_detected: 0,
          warnings: [err.message],
        });
      }
    }
    return {
      courses_checked: results.length,
      total_sources_checked: results.reduce((s, r) => s + r.sources_checked, 0),
      total_sources_unchanged: results.reduce((s, r) => s + r.sources_unchanged, 0),
      total_sources_changed: results.reduce((s, r) => s + r.sources_changed, 0),
      total_events_added: results.reduce((s, r) => s + r.events_added, 0),
      total_events_updated: results.reduce((s, r) => s + r.events_updated, 0),
      total_changes_detected: results.reduce((s, r) => s + r.changes_detected, 0),
      results,
    };
  }

  // Pass-through endpoints (/api/status, /api/llm/test, /api/prompt/*, /api/stateless/*)
  return rawFetchJson(url, options);
}

async function apiJson(url, options = {}) {
  if (state.storageMode === "browser") {
    return handleBrowserModeApi(url, options);
  }
  return rawFetchJson(url, options);
}

async function refreshAll() {
  const serverStatus = await rawFetchJson("/api/status");
  state.storageMode = serverStatus.storage_mode || "sqlite";
  state.serverStatus = serverStatus;

  let status;
  let courses;
  let allEvents;
  let changes;
  if (state.storageMode === "browser") {
    status = window.LocalStore.getStats(serverStatus);
    courses = window.LocalStore.listCourses();
    allEvents = window.LocalStore.listEvents({ includeDismissed: true });
    changes = window.LocalStore.listChanges(50);
  } else {
    [courses, allEvents, changes] = await Promise.all([
      rawFetchJson("/api/courses"),
      rawFetchJson("/api/events?include_dismissed=true"),
      rawFetchJson("/api/changes?limit=50"),
    ]);
    status = serverStatus;
  }

  const previousCourseIds = new Set(state.courses.map((c) => c.id));
  state.status = status;
  state.courses = courses;
  state.events = allEvents.filter((ev) => ev.review_status !== "dismissed");
  state.dismissedEvents = allEvents.filter((ev) => ev.review_status === "dismissed");
  state.changes = changes;

  // Auto-select newly added courses
  for (const c of courses) {
    if (!previousCourseIds.has(c.id)) {
      state.visibleCourseIds.add(c.id);
    }
  }
  // Remove deleted course IDs
  const validIds = new Set(courses.map((c) => c.id));
  for (const id of [...state.visibleCourseIds]) {
    if (!validIds.has(id)) state.visibleCourseIds.delete(id);
  }

  renderStatus();
  renderSidebar();
  renderCourseDropdowns();
  renderActiveView();
}

// ---------------------------------------------------------------------------
// Filtering
// ---------------------------------------------------------------------------

function getFilteredEvents() {
  const q = state.searchQuery.trim().toLowerCase();
  return state.events.filter((ev) => {
    if (state.courses.length > 0 && !state.visibleCourseIds.has(ev.course_id)) {
      return false;
    }
    const normalizedType = ev.event_type === "lecture" ? "other" : ev.event_type;
    if (!state.activeTypes.has(normalizedType)) {
      return false;
    }
    if (q) {
      const hay = `${ev.title} ${ev.description || ""} ${ev.course_code} ${ev.course_name} ${ev.professor || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

// ---------------------------------------------------------------------------
// Rendering: Status & Sidebar
// ---------------------------------------------------------------------------

function renderStatus() {
  const s = state.status;
  if (!s) return;

  document.getElementById("statDueWeek").textContent = s.due_this_week;
  document.getElementById("statUpcomingExams").textContent = s.upcoming_exams;
  document.getElementById("courseCountLabel").textContent = s.total_courses;

  const badge = document.getElementById("reviewTabBadge");
  const reviewCount = s.needs_review_count || 0;
  badge.textContent = reviewCount;
  badge.classList.toggle("hidden", reviewCount === 0);

  const pill = document.getElementById("llmStatusPill");
  const label = pill.querySelector(".status-label");
  pill.classList.remove("ready", "missing");
  const byok = loadByokConfig();
  const aiReady = Boolean(byok || s.llm_configured);

  if (byok) {
    pill.classList.add("ready");
    label.textContent = `AI: ${byok.preset || byok.provider} (BYOK)`;
    pill.title = `Using your browser API key (${byok.model || byok.provider}). Click to edit.`;
  } else if (s.llm_configured) {
    pill.classList.add("ready");
    label.textContent = `AI: ${s.llm_provider}`;
    pill.title = `Using server extractor: ${s.llm_provider} (${s.llm_model}). Click to override.`;
  } else {
    pill.classList.add("missing");
    label.textContent = "Add AI key";
    pill.title = "Click to add your own API key (or use the AI Prompt tab).";
  }

  const banner = document.getElementById("llmBanner");
  banner.classList.toggle("hidden", aiReady || state.bannerDismissed);

  const isDeployedBrowser = state.storageMode === "browser";
  document.getElementById("loadDemoBtn").classList.toggle("hidden", isDeployedBrowser);
  document.getElementById("emptyDemoBtn").classList.toggle("hidden", isDeployedBrowser);

  document.getElementById("recheckAllBtn").classList.toggle("hidden", s.total_courses === 0);
  document.getElementById("clearAllBtn").classList.toggle("hidden", s.total_courses === 0);
}

function renderSidebar() {
  const listEl = document.getElementById("courseList");
  const emptyEl = document.getElementById("sidebarEmptyHint");

  if (state.courses.length === 0) {
    listEl.innerHTML = "";
    emptyEl.classList.remove("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  listEl.innerHTML = state.courses
    .map((c) => {
      const checked = state.visibleCourseIds.has(c.id) ? "checked" : "";
      const profLine = c.professor ? `<div class="course-prof">${escapeHtml(c.professor)}</div>` : "";
      return `
        <div class="course-item" style="--course-color: ${escapeHtml(c.color)}">
          <input type="checkbox" class="course-check" data-course-id="${c.id}" ${checked} aria-label="Toggle ${escapeHtml(c.code)}" />
          <div class="course-meta" data-toggle-course="${c.id}">
            <div class="course-top-line">
              <span class="course-code">${escapeHtml(c.code)}</span>
              <span class="course-count">${c.event_count}</span>
            </div>
            <div class="course-name" title="${escapeHtml(c.name)}">${escapeHtml(c.name)}</div>
            ${profLine}
          </div>
          <div class="course-actions">
            <button class="course-action-btn" data-recheck-course="${c.id}" title="Re-check ${escapeHtml(c.code)} for deadline changes" aria-label="Re-check ${escapeHtml(c.code)}">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                <polyline points="23 4 23 10 17 10"></polyline>
                <polyline points="1 20 1 14 7 14"></polyline>
                <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>
              </svg>
            </button>
            <button class="course-action-btn" data-export-course="${c.id}" title="Export ${escapeHtml(c.code)} as .ics" aria-label="Export ${escapeHtml(c.code)} as .ics">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                <polyline points="7 10 12 15 17 10"></polyline>
                <line x1="12" y1="15" x2="12" y2="3"></line>
              </svg>
            </button>
            <button class="course-del-btn" data-delete-course="${c.id}" title="Delete ${escapeHtml(c.code)}">✕</button>
          </div>
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".course-check").forEach((cb) => {
    cb.addEventListener("change", (e) => {
      const id = Number(e.target.dataset.courseId);
      if (e.target.checked) state.visibleCourseIds.add(id);
      else state.visibleCourseIds.delete(id);
      renderActiveView();
    });
  });

  listEl.querySelectorAll("[data-toggle-course]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = Number(el.dataset.toggleCourse);
      if (state.visibleCourseIds.has(id)) state.visibleCourseIds.delete(id);
      else state.visibleCourseIds.add(id);
      renderSidebar();
      renderActiveView();
    });
  });

  listEl.querySelectorAll("[data-recheck-course]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.recheckCourse);
      const course = state.courses.find((c) => c.id === id);
      btn.disabled = true;
      showToast(`Re-checking ${course ? course.code : "course"}…`);
      try {
        const res = await apiJson(`/api/courses/${id}/recheck`, { method: "POST" });
        if (res.sources_checked === 0) {
          showToast(res.warnings[0] || "No saved URL sources to re-check.", "info");
        } else if (res.changes_detected > 0 || res.events_added > 0) {
          showToast(
            `${res.course_code}: ${res.changes_detected} change(s), ${res.events_added} new event(s)`,
            "success"
          );
        } else {
          showToast(`${res.course_code}: No changes detected (${res.sources_unchanged} unchanged)`, "success");
        }
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });
  });

  listEl.querySelectorAll("[data-export-course]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.exportCourse);
      const course = state.courses.find((c) => c.id === id);
      const courseEvents = state.events.filter((ev) => ev.course_id === id);
      try {
        await exportIcsEvents({
          events: courseEvents,
          calendarName: course ? `${course.code} — ${course.name}` : "Course",
          filename: course ? `${course.code}.ics` : "course.ics",
          sqliteUrl: `/api/export/ics?course_ids=${id}`,
        });
        if (course) showToast(`Exported ${course.code} (.ics)`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  listEl.querySelectorAll("[data-delete-course]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.deleteCourse);
      const course = state.courses.find((c) => c.id === id);
      if (!course) return;
      if (!confirm(`Delete ${course.code} (${course.name}) and all its events?`)) return;
      try {
        await apiJson(`/api/courses/${id}`, { method: "DELETE" });
        showToast(`Deleted ${course.code}`, "success");
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  const toggleAllBtn = document.getElementById("toggleAllCoursesBtn");
  toggleAllBtn.textContent =
    state.visibleCourseIds.size === state.courses.length ? "None" : "All";
}

function renderCourseDropdowns() {
  const urlSel = document.getElementById("urlCourseSelect");
  const pdfSel = document.getElementById("pdfCourseSelect");
  const manSel = document.getElementById("manualCourseSelect");
  const editSel = document.getElementById("editEventCourse");
  const jsonSel = document.getElementById("jsonCourseSelect");

  const optionsHtml = state.courses
    .map((c) => `<option value="${c.id}">${escapeHtml(c.code)} — ${escapeHtml(c.name)}</option>`)
    .join("");

  const prevUrl = urlSel.value;
  const prevPdf = pdfSel.value;
  const prevMan = manSel.value;
  const prevEdit = editSel ? editSel.value : "";
  const prevJson = jsonSel ? jsonSel.value : "";

  urlSel.innerHTML = `<option value="">+ Create new course automatically</option>${optionsHtml}`;
  pdfSel.innerHTML = `<option value="">+ Create new course automatically</option>${optionsHtml}`;
  manSel.innerHTML = optionsHtml || `<option value="">Add a course first</option>`;
  if (editSel) editSel.innerHTML = optionsHtml;
  if (jsonSel) jsonSel.innerHTML = `<option value="">+ Create new course automatically</option>${optionsHtml}`;

  if (prevUrl) urlSel.value = prevUrl;
  if (prevPdf) pdfSel.value = prevPdf;
  if (prevMan) manSel.value = prevMan;
  if (editSel && prevEdit) editSel.value = prevEdit;
  if (jsonSel && prevJson) jsonSel.value = prevJson;

  toggleNewCourseFields("url");
  toggleNewCourseFields("pdf");
}

function toggleNewCourseFields(prefix) {
  const sel = document.getElementById(`${prefix}CourseSelect`);
  const fields = document.getElementById(`${prefix}NewCourseFields`);
  if (!sel || !fields) return;
  fields.classList.toggle("hidden", sel.value !== "");
}

// ---------------------------------------------------------------------------
// Rendering: Main Views
// ---------------------------------------------------------------------------

function updatePeriodLabel() {
  const label = document.getElementById("periodLabel");
  if (state.view === "month") {
    label.textContent = `${MONTHS[state.anchorDate.getMonth()]} ${state.anchorDate.getFullYear()}`;
  } else if (state.view === "week") {
    const ws = startOfWeek(state.anchorDate);
    const we = addDays(ws, 6);
    const sFmt = ws.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const eFmt = we.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    label.textContent = `${sFmt} – ${eFmt}`;
  } else if (state.view === "review") {
    label.textContent = "Review & Verify Events";
  } else {
    label.textContent = "All Scheduled Events";
  }
}

function renderActiveView() {
  hideMorePopover();
  updatePeriodLabel();

  const emptyEl = document.getElementById("emptyState");
  const monthEl = document.getElementById("monthView");
  const weekEl = document.getElementById("weekView");
  const agendaEl = document.getElementById("agendaView");
  const reviewEl = document.getElementById("reviewView");

  const hasCourses = state.courses.length > 0;
  emptyEl.classList.toggle("hidden", hasCourses);
  monthEl.classList.toggle("hidden", !hasCourses || state.view !== "month");
  weekEl.classList.toggle("hidden", !hasCourses || state.view !== "week");
  agendaEl.classList.toggle("hidden", !hasCourses || state.view !== "agenda");
  reviewEl.classList.toggle("hidden", !hasCourses || state.view !== "review");

  if (!hasCourses) return;

  const events = getFilteredEvents();
  if (state.view === "month") {
    renderMonthView(monthEl, events);
  } else if (state.view === "week") {
    renderWeekView(weekEl, events);
  } else if (state.view === "review") {
    renderReviewView(reviewEl, events);
  } else {
    renderAgendaView(agendaEl, events);
  }
}

function groupEventsByDate(events) {
  const map = new Map();
  for (const ev of events) {
    if (!map.has(ev.due_date)) map.set(ev.due_date, []);
    map.get(ev.due_date).push(ev);
  }
  return map;
}

function renderMonthView(container, events) {
  const year = state.anchorDate.getFullYear();
  const month = state.anchorDate.getMonth();
  const firstOfMonth = new Date(year, month, 1);
  const lastOfMonth = new Date(year, month + 1, 0);
  const gridStart = startOfWeek(firstOfMonth);
  const totalCells = Math.ceil((firstOfMonth.getDay() + lastOfMonth.getDate()) / 7) * 7;
  const todayStr = toISODate(new Date());
  const byDate = groupEventsByDate(events);

  const weekdayHtml = WEEKDAYS.map((w) => `<div class="weekday-cell">${w}</div>`).join("");

  let cellsHtml = "";
  for (let i = 0; i < totalCells; i++) {
    const cellDate = addDays(gridStart, i);
    const iso = toISODate(cellDate);
    const isOtherMonth = cellDate.getMonth() !== month;
    const isToday = iso === todayStr;
    const dayEvents = byDate.get(iso) || [];
    const maxVisible = 3;
    const visible = dayEvents.slice(0, maxVisible);
    const overflow = dayEvents.length - visible.length;

    const pillsHtml = visible
      .map((ev) => {
        const timeShort = ev.due_time ? `<span class="event-pill-time">${formatTime12(ev.due_time).replace(" ", "")}</span>` : "";
        const reviewDot = ev.review_status === "needs_review" ? `<span class="review-dot" title="Needs review"></span>` : "";
        return `
          <button
            class="event-pill type-${escapeHtml(ev.event_type)}"
            style="--ev-color: ${escapeHtml(ev.course_color)}"
            data-event-id="${ev.id}"
            title="${escapeHtml(ev.course_code + " • " + ev.title)}"
          >
            ${reviewDot}
            <span class="event-pill-code">${escapeHtml(ev.course_code)}</span>
            <span class="event-pill-title">${escapeHtml(ev.title)}</span>
            ${timeShort}
          </button>
        `;
      })
      .join("");

    const moreHtml =
      overflow > 0
        ? `<button class="more-btn" data-jump-agenda="${iso}">+${overflow} more</button>`
        : "";

    cellsHtml += `
      <div class="day-cell ${isOtherMonth ? "other-month" : ""} ${isToday ? "today" : ""}" data-add-date="${iso}" title="Click to add an event on ${escapeHtml(iso)}">
        <div class="day-header">
          <span class="day-add-hint" aria-hidden="true">+</span>
          <span class="day-number">${cellDate.getDate()}</span>
        </div>
        <div class="day-events">
          ${pillsHtml}
          ${moreHtml}
        </div>
      </div>
    `;
  }

  container.innerHTML = `
    <div class="weekday-row">${weekdayHtml}</div>
    <div class="month-grid">${cellsHtml}</div>
  `;

  bindEventClicks(container);
  bindDateCellClicks(container);
  container.querySelectorAll("[data-jump-agenda]").forEach((btn) => {
    const iso = btn.dataset.jumpAgenda;
    const hiddenEvents = (byDate.get(iso) || []).slice(3);

    btn.addEventListener("mouseenter", () => showMorePopover(btn, iso, hiddenEvents));
    btn.addEventListener("focus", () => showMorePopover(btn, iso, hiddenEvents));
    btn.addEventListener("mouseleave", hideMorePopover);
    btn.addEventListener("blur", hideMorePopover);
    btn.addEventListener("click", () => {
      hideMorePopover();
      state.anchorDate = parseISODate(iso);
      setView("week");
    });
  });
}

let morePopoverEl = null;

function getMorePopoverEl() {
  if (!morePopoverEl) {
    morePopoverEl = document.createElement("div");
    morePopoverEl.className = "more-popover hidden";
    morePopoverEl.setAttribute("role", "tooltip");
    document.body.appendChild(morePopoverEl);
  }
  return morePopoverEl;
}

function showMorePopover(anchorBtn, iso, hiddenEvents) {
  if (!hiddenEvents || hiddenEvents.length === 0) return;
  const pop = getMorePopoverEl();
  const dateLabel = formatShortDate(iso);

  const itemsHtml = hiddenEvents
    .map((ev) => {
      const typeLabel = TYPE_LABELS[ev.event_type] || "Other";
      const timeLabel = ev.due_time ? formatTime12(ev.due_time) : "All day";
      const reviewFlag = ev.review_status === "needs_review" ? " · Needs review" : "";
      return `
        <div class="more-popover-item" style="--ev-color: ${escapeHtml(ev.course_color)}">
          <div class="more-popover-top">
            <span class="more-popover-code">${escapeHtml(ev.course_code)}</span>
            <span class="badge badge-${escapeHtml(ev.event_type)}">${escapeHtml(typeLabel)}</span>
          </div>
          <div class="more-popover-title">${escapeHtml(ev.title)}</div>
          <div class="more-popover-meta">${escapeHtml(timeLabel + reviewFlag)}</div>
        </div>
      `;
    })
    .join("");

  pop.innerHTML = `
    <div class="more-popover-header">
      <span>${escapeHtml(dateLabel)}</span>
      <span>${hiddenEvents.length} more</span>
    </div>
    ${itemsHtml}
    <div class="more-popover-hint">Click to view in Week</div>
  `;

  // Measure then clamp cleanly inside the viewport
  pop.style.left = "0px";
  pop.style.top = "0px";
  pop.classList.remove("hidden");

  const anchorRect = anchorBtn.getBoundingClientRect();
  const popRect = pop.getBoundingClientRect();
  const margin = 8;

  let left = anchorRect.left;
  if (left + popRect.width > window.innerWidth - margin) {
    left = Math.max(margin, window.innerWidth - popRect.width - margin);
  }

  let top = anchorRect.bottom + 6;
  if (top + popRect.height > window.innerHeight - margin) {
    top = Math.max(margin, anchorRect.top - popRect.height - 6);
  }

  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

function hideMorePopover() {
  if (morePopoverEl) {
    morePopoverEl.classList.add("hidden");
  }
}

function renderWeekView(container, events) {
  const ws = startOfWeek(state.anchorDate);
  const todayStr = toISODate(new Date());
  const byDate = groupEventsByDate(events);

  let colsHtml = "";
  for (let i = 0; i < 7; i++) {
    const d = addDays(ws, i);
    const iso = toISODate(d);
    const isToday = iso === todayStr;
    const dayEvents = byDate.get(iso) || [];

    const cardsHtml = dayEvents.length
      ? dayEvents
          .map((ev) => {
            const typeLabel = TYPE_LABELS[ev.event_type] || "Other";
            const metaParts = [];
            if (ev.due_time) metaParts.push(formatTime12(ev.due_time));
            if (ev.weight) metaParts.push(ev.weight);
            if (ev.location) metaParts.push(ev.location);
            return `
              <button
                class="week-card"
                style="--ev-color: ${escapeHtml(ev.course_color)}"
                data-event-id="${ev.id}"
              >
                <div class="week-card-top">
                  <span class="week-card-code">${escapeHtml(ev.course_code)}</span>
                  <span class="badge badge-${escapeHtml(ev.event_type)}">${escapeHtml(typeLabel)}</span>
                </div>
                <div class="week-card-title">${escapeHtml(ev.title)}</div>
                ${metaParts.length ? `<div class="week-card-meta">${escapeHtml(metaParts.join(" · "))}</div>` : ""}
              </button>
            `;
          })
          .join("")
      : `<div class="week-empty">No deadlines</div>`;

    colsHtml += `
      <div class="week-col ${isToday ? "today" : ""}" data-add-date="${iso}" title="Click to add an event on ${escapeHtml(iso)}">
        <div class="week-col-header">
          <span class="week-day-name">${WEEKDAYS[d.getDay()]}</span>
          <span class="week-day-num">${d.getDate()}</span>
        </div>
        <div class="week-col-body">${cardsHtml}</div>
      </div>
    `;
  }

  container.innerHTML = colsHtml;
  bindEventClicks(container);
  bindDateCellClicks(container);
}

function openAddEventForDate(iso) {
  openModal("manual");
  const dateInput = document.getElementById("manualDate");
  if (dateInput) dateInput.value = iso;
  const titleInput = document.getElementById("manualTitle");
  if (titleInput) setTimeout(() => titleInput.focus(), 40);
}

function bindDateCellClicks(container) {
  container.querySelectorAll("[data-add-date]").forEach((cell) => {
    cell.addEventListener("click", (e) => {
      if (e.target.closest("[data-event-id], [data-jump-agenda]")) return;
      hideMorePopover();
      openAddEventForDate(cell.dataset.addDate);
    });
  });
}

function renderAgendaView(container, events) {
  if (events.length === 0) {
    container.innerHTML = `
      <div class="empty-state" style="padding: 40px 20px;">
        <h2>No matching events</h2>
        <p>Try enabling more courses, event types, or clearing your search query.</p>
      </div>
    `;
    return;
  }

  const today = new Date();
  const todayStr = toISODate(today);
  const weekEndStr = toISODate(addDays(today, 7));
  const nextWeekEndStr = toISODate(addDays(today, 14));

  const groups = [
    { key: "past", label: "Past / Earlier", items: [] },
    { key: "today", label: "Today", items: [] },
    { key: "week", label: "Next 7 Days", items: [] },
    { key: "next", label: "Following Week", items: [] },
    { key: "later", label: "Later This Term", items: [] },
  ];

  const byKey = Object.fromEntries(groups.map((g) => [g.key, g]));
  for (const ev of events) {
    if (ev.due_date < todayStr) byKey.past.items.push(ev);
    else if (ev.due_date === todayStr) byKey.today.items.push(ev);
    else if (ev.due_date <= weekEndStr) byKey.week.items.push(ev);
    else if (ev.due_date <= nextWeekEndStr) byKey.next.items.push(ev);
    else byKey.later.items.push(ev);
  }

  container.innerHTML = groups
    .filter((g) => g.items.length > 0)
    .map((g) => {
      const cards = g.items
        .map((ev) => {
          const typeLabel = TYPE_LABELS[ev.event_type] || "Other";
          const subParts = [`<span>${escapeHtml(ev.course_name)}</span>`];
          if (ev.professor) subParts.push(`<span>${escapeHtml(ev.professor)}</span>`);
          if (ev.location) subParts.push(`<span>📍 ${escapeHtml(ev.location)}</span>`);

          return `
            <button
              class="agenda-card"
              style="--ev-color: ${escapeHtml(ev.course_color)}"
              data-event-id="${ev.id}"
            >
              <div class="agenda-date-col">
                <span class="agenda-day">${formatShortDate(ev.due_date)}</span>
                <span class="agenda-time">${ev.due_time ? formatTime12(ev.due_time) : "All day"}</span>
              </div>
              <div class="agenda-main">
                <div class="agenda-title-row">
                  <span class="agenda-title">${escapeHtml(ev.title)}</span>
                </div>
                <div class="agenda-sub">${subParts.join(" · ")}</div>
              </div>
              <div class="agenda-right">
                ${ev.review_status === "needs_review" ? `<span class="badge badge-review">Needs review</span>` : ""}
                <span class="badge badge-course" style="color:${escapeHtml(ev.course_color)}">${escapeHtml(ev.course_code)}</span>
                <span class="badge badge-${escapeHtml(ev.event_type)}">${escapeHtml(typeLabel)}</span>
                ${ev.weight ? `<span class="badge badge-weight">${escapeHtml(ev.weight)}</span>` : ""}
              </div>
            </button>
          `;
        })
        .join("");

      return `
        <div class="agenda-group">
          <h3 class="agenda-group-title">
            ${escapeHtml(g.label)}
            <span class="group-count">${g.items.length}</span>
          </h3>
          ${cards}
        </div>
      `;
    })
    .join("");

  bindEventClicks(container);
}

function renderReviewView(container, events) {
  const pending = events.filter((ev) => ev.review_status === "needs_review");
  const dismissed = state.dismissedEvents;

  const headerHtml = `
    <div class="review-header-bar">
      <div>
        <strong>${pending.length} event${pending.length === 1 ? "" : "s"} awaiting review</strong>
        <p>Low- and medium-confidence dates extracted by AI are queued here so you can verify, edit, or dismiss them.</p>
      </div>
      ${pending.length > 0 ? `<button id="approveAllBtn" class="btn btn-primary btn-sm">Approve All (${pending.length})</button>` : ""}
    </div>
  `;

  const pendingHtml = pending.length
    ? pending
        .map((ev) => {
          const typeLabel = TYPE_LABELS[ev.event_type] || "Other";
          const timeLabel = ev.due_time ? ` · ${formatTime12(ev.due_time)}` : "";
          return `
            <div class="review-card" style="--ev-color: ${escapeHtml(ev.course_color)}">
              <div class="review-card-info">
                <div class="agenda-title-row">
                  <span class="review-card-title">${escapeHtml(ev.title)}</span>
                  <span class="badge badge-review">Needs review</span>
                  <span class="badge badge-${escapeHtml(ev.event_type)}">${escapeHtml(typeLabel)}</span>
                </div>
                <div class="review-card-meta">
                  <strong style="color:${escapeHtml(ev.course_color)}">${escapeHtml(ev.course_code)}</strong>
                  <span>${formatReadableDate(ev.due_date)}${timeLabel}</span>
                  <span>Confidence: <span class="confidence-${ev.confidence}">${escapeHtml(ev.confidence)}</span></span>
                  ${ev.weight ? `<span>Weight: ${escapeHtml(ev.weight)}</span>` : ""}
                </div>
              </div>
              <div class="review-card-actions">
                <button class="btn btn-primary btn-sm" data-review-status="approved" data-review-id="${ev.id}">Approve</button>
                <button class="btn btn-secondary btn-sm" data-review-edit="${ev.id}">Edit</button>
                <button class="btn btn-ghost-danger btn-sm" data-review-status="dismissed" data-review-id="${ev.id}">Dismiss</button>
              </div>
            </div>
          `;
        })
        .join("")
    : `
      <div class="empty-state" style="padding: 36px 20px;">
        <h2>All caught up</h2>
        <p>Every visible event has been approved. You can still click any event on the calendar to edit its details or flag it for review.</p>
      </div>
    `;

  const dismissedHtml = dismissed.length
    ? `
      <details class="dismissed-section">
        <summary>Dismissed events (${dismissed.length}) — hidden from calendar &amp; .ics export</summary>
        <div class="dismissed-list">
          ${dismissed
            .map(
              (ev) => `
              <div class="review-card is-dismissed" style="--ev-color: ${escapeHtml(ev.course_color)}">
                <div class="review-card-info">
                  <div class="agenda-title-row">
                    <span class="review-card-title">${escapeHtml(ev.title)}</span>
                    <span class="badge badge-dismissed">Dismissed</span>
                  </div>
                  <div class="review-card-meta">
                    <strong>${escapeHtml(ev.course_code)}</strong>
                    <span>${formatShortDate(ev.due_date)}</span>
                  </div>
                </div>
                <div class="review-card-actions">
                  <button class="btn btn-secondary btn-sm" data-review-status="approved" data-review-id="${ev.id}">Restore</button>
                </div>
              </div>
            `
            )
            .join("")}
        </div>
      </details>
    `
    : "";

  const changesHtml = state.changes.length
    ? `
      <div class="changes-section">
        <h3 class="agenda-group-title">
          Detected Deadline Changes
          <span class="group-count">${state.changes.length}</span>
        </h3>
        ${state.changes
          .map((ch) => {
            const label = FIELD_LABELS[ch.field_name] || ch.field_name;
            const when = ch.detected_at ? new Date(ch.detected_at).toLocaleString() : "";
            return `
              <div class="change-card" style="--ev-color: ${escapeHtml(ch.course_color)}">
                <div class="change-card-main">
                  <div class="agenda-title-row">
                    <strong>${escapeHtml(ch.event_title)}</strong>
                    <span class="badge badge-course" style="color:${escapeHtml(ch.course_color)}">${escapeHtml(ch.course_code)}</span>
                  </div>
                  <div class="change-diff">
                    <span><strong>${escapeHtml(label)}:</strong></span>
                    <span class="change-old">${escapeHtml(ch.old_value ?? "none")}</span>
                    <span>→</span>
                    <span class="change-new">${escapeHtml(ch.new_value ?? "none")}</span>
                    ${when ? `<span class="muted">· ${escapeHtml(when)}</span>` : ""}
                  </div>
                </div>
                <div class="review-card-actions">
                  <button class="btn btn-secondary btn-sm" data-open-change-event="${ch.event_id}">View</button>
                  <button class="btn btn-ghost-danger btn-sm" data-dismiss-change="${ch.id}">Acknowledge</button>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>
    `
    : "";

  container.innerHTML = headerHtml + pendingHtml + changesHtml + dismissedHtml;

  container.querySelectorAll("[data-open-change-event]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.dataset.openChangeEvent);
      const ev = state.events.find((x) => x.id === id) || state.dismissedEvents.find((x) => x.id === id);
      if (ev) openDrawer(ev, false);
    });
  });

  container.querySelectorAll("[data-dismiss-change]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.dismissChange);
      try {
        await apiJson(`/api/changes/${id}`, { method: "DELETE" });
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  const approveAllBtn = document.getElementById("approveAllBtn");
  if (approveAllBtn) {
    approveAllBtn.addEventListener("click", async () => {
      try {
        const res = await apiJson("/api/events/approve-all", { method: "POST" });
        showToast(`Approved ${res.approved_count} event(s)`, "success");
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  container.querySelectorAll("[data-review-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.reviewId);
      const nextStatus = btn.dataset.reviewStatus;
      try {
        await apiJson(`/api/events/${id}`, {
          method: "PATCH",
          body: JSON.stringify({ review_status: nextStatus }),
        });
        const label = nextStatus === "approved" ? "Approved event" : "Dismissed event";
        showToast(label, "success");
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  container.querySelectorAll("[data-review-edit]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.dataset.reviewEdit);
      const ev = state.events.find((x) => x.id === id);
      if (ev) openDrawer(ev, true);
    });
  });
}

function bindEventClicks(container) {
  container.querySelectorAll("[data-event-id]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = Number(el.dataset.eventId);
      const ev = state.events.find((x) => x.id === id);
      if (ev) openDrawer(ev);
    });
  });
}

// ---------------------------------------------------------------------------
// Drawer & Modal
// ---------------------------------------------------------------------------

function setDrawerEditMode(editing) {
  state.drawerEditing = editing;
  document.getElementById("drawerReadView").classList.toggle("hidden", editing);
  document.getElementById("drawerEditForm").classList.toggle("hidden", !editing);
  document.getElementById("toggleEditEventBtn").textContent = editing ? "Done" : "Edit";
  document.getElementById("editFormFeedback").classList.add("hidden");

  if (editing && state.selectedEvent) {
    const ev = state.selectedEvent;
    document.getElementById("editEventTitle").value = ev.title || "";
    document.getElementById("editEventCourse").value = String(ev.course_id);
    document.getElementById("editEventType").value = ev.event_type || "other";
    document.getElementById("editEventDate").value = ev.due_date || "";
    document.getElementById("editEventTime").value = ev.due_time || "";
    document.getElementById("editEventWeight").value = ev.weight || "";
    document.getElementById("editEventConfidence").value = ev.confidence || "medium";
    document.getElementById("editEventStatus").value = ev.review_status || "approved";
    document.getElementById("editEventLocation").value = ev.location || "";
    document.getElementById("editEventSource").value = ev.source_url || "";
    document.getElementById("editEventDescription").value = ev.description || "";
  }
}

function openDrawer(ev, startEditing = false) {
  state.selectedEvent = ev;
  const statusLabels = {
    approved: "Approved",
    needs_review: "Needs Review",
    dismissed: "Dismissed",
  };
  const statusBadgeClass =
    ev.review_status === "needs_review"
      ? "badge-review"
      : ev.review_status === "dismissed"
        ? "badge-dismissed"
        : "badge-approved";

  document.getElementById("drawerBadges").innerHTML = `
    <span class="badge badge-course" style="color:${escapeHtml(ev.course_color)}">${escapeHtml(ev.course_code)}</span>
    <span class="badge badge-${escapeHtml(ev.event_type)}">${escapeHtml(TYPE_LABELS[ev.event_type] || "Other")}</span>
    <span class="badge ${statusBadgeClass}">${escapeHtml(statusLabels[ev.review_status] || "Approved")}</span>
  `;
  document.getElementById("drawerTitle").textContent = ev.title;
  document.getElementById("drawerCourse").textContent = ev.professor
    ? `${ev.course_name} · ${ev.professor}`
    : ev.course_name;
  document.getElementById("drawerDate").textContent = formatReadableDate(ev.due_date);

  const timeRow = document.getElementById("drawerTimeRow");
  timeRow.classList.toggle("hidden", !ev.due_time);
  document.getElementById("drawerTime").textContent = ev.due_time ? formatTime12(ev.due_time) : "";

  const locRow = document.getElementById("drawerLocationRow");
  locRow.classList.toggle("hidden", !ev.location);
  document.getElementById("drawerLocation").textContent = ev.location || "";

  const weightRow = document.getElementById("drawerWeightRow");
  weightRow.classList.toggle("hidden", !ev.weight);
  document.getElementById("drawerWeight").textContent = ev.weight || "";

  const confEl = document.getElementById("drawerConfidence");
  confEl.textContent = ev.confidence ? ev.confidence[0].toUpperCase() + ev.confidence.slice(1) : "Medium";
  confEl.className = `detail-value confidence-${ev.confidence || "medium"}`;

  const revEl = document.getElementById("drawerReviewStatus");
  revEl.textContent = statusLabels[ev.review_status] || "Approved";

  document.getElementById("drawerApproveBtn").classList.toggle("hidden", ev.review_status === "approved");
  document.getElementById("drawerFlagBtn").classList.toggle("hidden", ev.review_status === "needs_review");
  document.getElementById("drawerDismissBtn").classList.toggle("hidden", ev.review_status === "dismissed");

  const sourceRow = document.getElementById("drawerSourceRow");
  const sourceLink = document.getElementById("drawerSourceLink");
  if (ev.source_url) {
    sourceRow.classList.remove("hidden");
    sourceLink.href = ev.source_url;
    sourceLink.textContent = ev.source_url;
  } else {
    sourceRow.classList.add("hidden");
  }

  const descWrap = document.getElementById("drawerDescriptionWrap");
  descWrap.classList.toggle("hidden", !ev.description);
  document.getElementById("drawerDescription").textContent = ev.description || "";

  const evChanges = state.changes.filter((ch) => ch.event_id === ev.id);
  const changesWrap = document.getElementById("drawerChangesWrap");
  const changesList = document.getElementById("drawerChangesList");
  changesWrap.classList.toggle("hidden", evChanges.length === 0);
  changesList.innerHTML = evChanges
    .map((ch) => {
      const label = FIELD_LABELS[ch.field_name] || ch.field_name;
      const when = ch.detected_at ? new Date(ch.detected_at).toLocaleString() : "";
      return `
        <div class="change-history-item">
          <div>
            <strong>${escapeHtml(label)}:</strong>
            <span class="change-old">${escapeHtml(ch.old_value ?? "none")}</span>
            →
            <span class="change-new">${escapeHtml(ch.new_value ?? "none")}</span>
          </div>
          <span class="change-history-time">${escapeHtml(when)}</span>
        </div>
      `;
    })
    .join("");

  setDrawerEditMode(startEditing);
  document.getElementById("drawerBackdrop").classList.remove("hidden");
  document.getElementById("eventDrawer").classList.remove("hidden");
}

function closeDrawer() {
  state.selectedEvent = null;
  state.drawerEditing = false;
  document.getElementById("drawerBackdrop").classList.add("hidden");
  document.getElementById("eventDrawer").classList.add("hidden");
}

function openModal(initialTab = "batch") {
  document.getElementById("modalBackdrop").classList.remove("hidden");
  document.getElementById("addModal").classList.remove("hidden");
  setModalTab(initialTab);
  clearFormFeedback();
  updateBatchKeyWarning();
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.add("hidden");
  document.getElementById("addModal").classList.add("hidden");
}

function applyByokPresetToForm(presetKey) {
  const preset = BYOK_PRESETS[presetKey] || BYOK_PRESETS.gemini;
  const showBaseUrl = preset.provider === "openai";
  document.getElementById("byokBaseUrlRow").classList.toggle("hidden", !showBaseUrl);
  document.getElementById("byokHelpLink").innerHTML = preset.helpHtml;
  document.getElementById("byokModel").value = preset.model;
  document.getElementById("byokFallbackModel").value = preset.fallbackModel || "";
  document.getElementById("byokBaseUrl").value = preset.baseUrl;
}

function openSettingsModal() {
  const cfg = loadByokConfig();
  const presetKey = (cfg && cfg.preset) || "gemini";
  document.getElementById("byokPreset").value = presetKey;
  applyByokPresetToForm(presetKey);
  if (cfg) {
    document.getElementById("byokApiKey").value = cfg.apiKey || "";
    if (cfg.model) document.getElementById("byokModel").value = cfg.model;
    if (cfg.fallbackModel !== undefined) {
      document.getElementById("byokFallbackModel").value = cfg.fallbackModel;
    }
    if (cfg.baseUrl) document.getElementById("byokBaseUrl").value = cfg.baseUrl;
  } else {
    document.getElementById("byokApiKey").value = "";
  }
  document.getElementById("byokFeedback").classList.add("hidden");
  document.getElementById("byokForm").classList.remove("hidden");
  document.getElementById("settingsBackdrop").classList.remove("hidden");
  document.getElementById("settingsModal").classList.remove("hidden");
}

function closeSettingsModal() {
  document.getElementById("settingsBackdrop").classList.add("hidden");
  document.getElementById("settingsModal").classList.add("hidden");
}

function readByokFormConfig() {
  const presetKey = document.getElementById("byokPreset").value;
  const preset = BYOK_PRESETS[presetKey] || BYOK_PRESETS.gemini;
  return {
    preset: presetKey,
    provider: preset.provider,
    apiKey: document.getElementById("byokApiKey").value.trim(),
    model: document.getElementById("byokModel").value.trim(),
    fallbackModel: document.getElementById("byokFallbackModel").value.trim(),
    baseUrl: preset.provider === "openai" ? document.getElementById("byokBaseUrl").value.trim() : "",
  };
}

function setModalTab(tabName) {
  document.querySelectorAll("#addModal .modal-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll("#addModal .tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.panel !== tabName);
  });
}

function showFormFeedback(id, message, kind = "info", onRetry = null) {
  const el = document.getElementById(id);
  el.className = `form-feedback ${kind}`;
  el.textContent = message;
  if (onRetry) {
    const row = document.createElement("div");
    row.className = "feedback-retry-row";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary btn-sm";
    btn.textContent = "Retry (Primary → Fallback)";
    btn.addEventListener("click", onRetry);
    row.appendChild(btn);
    el.appendChild(row);
  }
  el.classList.remove("hidden");
}

function clearFormFeedback() {
  ["batchFormFeedback", "icsFormFeedback", "urlFormFeedback", "pdfFormFeedback", "manualFormFeedback", "promptFormFeedback"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
  const batchList = document.getElementById("batchResultsList");
  if (batchList) {
    batchList.innerHTML = "";
    batchList.classList.add("hidden");
  }
}

function updateBatchKeyWarning() {
  const warnEl = document.getElementById("batchNoKeyWarning");
  if (!warnEl) return;
  const hasKey = Boolean(loadByokConfig() || (state.status && state.status.llm_configured));
  warnEl.classList.toggle("hidden", hasKey);
}

function setView(viewName) {
  state.view = viewName;
  document.querySelectorAll(".view-btn").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  renderActiveView();
}

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("schedule-max-theme", theme);
  document.getElementById("themeIconSun").classList.toggle("hidden", theme === "dark");
  document.getElementById("themeIconMoon").classList.toggle("hidden", theme !== "dark");
}

// ---------------------------------------------------------------------------
// Event Listeners
// ---------------------------------------------------------------------------

function wireEvents() {
  // Theme
  const savedTheme = localStorage.getItem("schedule-max-theme") || "light";
  applyTheme(savedTheme);
  document.getElementById("themeToggleBtn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  // View switcher
  document.querySelectorAll(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });

  // Navigation
  document.getElementById("todayBtn").addEventListener("click", () => {
    state.anchorDate = new Date();
    renderActiveView();
  });
  document.getElementById("prevBtn").addEventListener("click", () => {
    if (state.view === "month") {
      state.anchorDate = new Date(state.anchorDate.getFullYear(), state.anchorDate.getMonth() - 1, 1);
    } else if (state.view === "week") {
      state.anchorDate = addDays(state.anchorDate, -7);
    }
    renderActiveView();
  });
  document.getElementById("nextBtn").addEventListener("click", () => {
    if (state.view === "month") {
      state.anchorDate = new Date(state.anchorDate.getFullYear(), state.anchorDate.getMonth() + 1, 1);
    } else if (state.view === "week") {
      state.anchorDate = addDays(state.anchorDate, 7);
    }
    renderActiveView();
  });

  // Search
  document.getElementById("searchInput").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderActiveView();
  });

  // Type filters
  document.querySelectorAll(".type-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const t = chip.dataset.type;
      if (state.activeTypes.has(t)) {
        state.activeTypes.delete(t);
        chip.classList.remove("active");
      } else {
        state.activeTypes.add(t);
        chip.classList.add("active");
      }
      renderActiveView();
    });
  });

  document.getElementById("resetTypeFiltersBtn").addEventListener("click", () => {
    state.activeTypes = new Set(["exam", "hw", "quiz", "project", "other"]);
    document.querySelectorAll(".type-chip").forEach((c) => c.classList.add("active"));
    renderActiveView();
  });

  document.getElementById("toggleAllCoursesBtn").addEventListener("click", () => {
    if (state.visibleCourseIds.size === state.courses.length) {
      state.visibleCourseIds.clear();
    } else {
      state.visibleCourseIds = new Set(state.courses.map((c) => c.id));
    }
    renderSidebar();
    renderActiveView();
  });

  // Banner dismiss & shortcuts
  document.getElementById("bannerDismissBtn").addEventListener("click", () => {
    state.bannerDismissed = true;
    document.getElementById("llmBanner").classList.add("hidden");
  });
  document.getElementById("bannerOpenSettingsBtn").addEventListener("click", openSettingsModal);
  document.getElementById("bannerOpenPromptBtn").addEventListener("click", () => openModal("prompt"));

  // BYOK Settings Modal
  document.getElementById("openSettingsBtn").addEventListener("click", openSettingsModal);
  document.getElementById("llmStatusPill").addEventListener("click", openSettingsModal);
  document.getElementById("closeSettingsBtn").addEventListener("click", closeSettingsModal);
  document.getElementById("settingsBackdrop").addEventListener("click", closeSettingsModal);
  document.getElementById("settingsOpenPromptBtn").addEventListener("click", () => {
    closeSettingsModal();
    openModal("prompt");
    const sel = document.getElementById("promptSourceType");
    sel.value = "url";
    sel.dispatchEvent(new Event("change"));
  });
  document.getElementById("settingsOpenPdfBtn").addEventListener("click", () => {
    closeSettingsModal();
    openModal("prompt");
    const sel = document.getElementById("promptSourceType");
    sel.value = "pdf";
    sel.dispatchEvent(new Event("change"));
  });
  document.getElementById("byokPreset").addEventListener("change", (e) => {
    applyByokPresetToForm(e.target.value);
  });
  document.getElementById("toggleByokKeyVis").addEventListener("click", (e) => {
    const inp = document.getElementById("byokApiKey");
    const isPw = inp.type === "password";
    inp.type = isPw ? "text" : "password";
    e.target.textContent = isPw ? "Hide" : "Show";
  });
  document.getElementById("clearByokBtn").addEventListener("click", () => {
    saveByokConfig(null);
    document.getElementById("byokApiKey").value = "";
    showFormFeedback("byokFeedback", "Cleared saved browser API key.", "info");
    renderStatus();
  });
  document.getElementById("testByokBtn").addEventListener("click", async () => {
    const cfg = readByokFormConfig();
    if (!cfg.apiKey) {
      showFormFeedback("byokFeedback", "Paste an API key first to test it.", "error");
      return;
    }
    const btn = document.getElementById("testByokBtn");
    btn.disabled = true;
    btn.textContent = "Testing…";
    try {
      const resp = await fetch("/api/llm/test", {
        method: "POST",
        headers: getByokHeaders(cfg),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Connection failed.");
      showFormFeedback("byokFeedback", data.message, "success");
    } catch (err) {
      showFormFeedback("byokFeedback", err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Test Key";
    }
  });
  document.getElementById("byokForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const cfg = readByokFormConfig();
    if (!cfg.apiKey) {
      showFormFeedback("byokFeedback", "Please paste an API key (or click Clear Key).", "error");
      return;
    }
    saveByokConfig(cfg);
    renderStatus();
    closeSettingsModal();
    showToast(`Saved ${cfg.preset} API key in this browser`, "success");
  });

  // Zero-key Copy Prompt / Paste JSON Tab
  document.getElementById("promptSourceType").addEventListener("change", (e) => {
    const isPdf = e.target.value === "pdf";
    document.getElementById("promptUrlInputs").classList.toggle("hidden", isPdf);
    document.getElementById("promptPdfInputs").classList.toggle("hidden", !isPdf);
  });

  document.getElementById("buildPromptBtn").addEventListener("click", async () => {
    const sourceType = document.getElementById("promptSourceType").value;
    const btn = document.getElementById("buildPromptBtn");
    btn.disabled = true;
    btn.textContent = "Scraping…";
    showFormFeedback("promptFormFeedback", "Fetching source and preparing clean prompt…", "info");

    try {
      let res;
      if (sourceType === "pdf") {
        const file = document.getElementById("promptPdfFile").files[0];
        if (!file) throw new Error("Choose a PDF file first.");
        const fd = new FormData();
        fd.append("file", file);
        res = await apiJson("/api/prompt/build-pdf", { method: "POST", body: fd });
      } else {
        const urls = document
          .getElementById("promptUrlsTextarea")
          .value.split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
        if (!urls.length) throw new Error("Enter at least one professor URL.");
        res = await apiJson("/api/prompt/build", {
          method: "POST",
          body: JSON.stringify({
            urls,
            follow_links: document.getElementById("promptFollowLinks").checked,
          }),
        });
      }

      state.lastPromptSourceUrls = res.source_urls || [];
      const box = document.getElementById("generatedPromptBox");
      box.value = res.prompt;
      box.classList.remove("hidden");
      document.getElementById("copyPromptBtn").classList.remove("hidden");
      document.getElementById("promptStatsLabel").textContent =
        `${res.pages_fetched} page(s), ${res.pdfs_parsed} PDF(s) • ${res.char_count.toLocaleString()} chars`;
      showFormFeedback(
        "promptFormFeedback",
        "Prompt ready! Click Copy Prompt, paste it into ChatGPT/Gemini/Claude, then paste the JSON reply below.",
        "success"
      );
    } catch (err) {
      showFormFeedback("promptFormFeedback", err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Prepare Prompt";
    }
  });

  document.getElementById("copyPromptBtn").addEventListener("click", async () => {
    const box = document.getElementById("generatedPromptBox");
    try {
      await navigator.clipboard.writeText(box.value);
      showToast("Prompt copied! Paste it into ChatGPT, Gemini, or Claude.", "success");
    } catch {
      box.select();
      document.execCommand("copy");
      showToast("Prompt selected & copied.", "success");
    }
  });

  document.getElementById("jsonIngestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawJson = document.getElementById("pastedJsonTextarea").value.trim();
    if (!rawJson) {
      showFormFeedback("promptFormFeedback", "Paste the JSON response first.", "error");
      return;
    }
    const courseIdVal = document.getElementById("jsonCourseSelect").value;
    const submitBtn = document.getElementById("jsonSubmitBtn");
    submitBtn.disabled = true;
    submitBtn.textContent = "Importing…";
    try {
      const res = await apiJson("/api/ingest/json", {
        method: "POST",
        body: JSON.stringify({
          course_id: courseIdVal ? Number(courseIdVal) : null,
          source_urls: state.lastPromptSourceUrls,
          raw_json: rawJson,
        }),
      });
      const lines = [
        `Imported into ${res.course.code}: ${res.events_added} event(s) added` +
          (res.events_skipped_duplicate ? `, ${res.events_skipped_duplicate} duplicate(s) skipped` : ""),
      ];
      if (res.warnings?.length) lines.push(...res.warnings.slice(0, 3).map((w) => `Note: ${w}`));
      showFormFeedback("promptFormFeedback", lines.join("\n"), res.events_added > 0 ? "success" : "warning");
      document.getElementById("pastedJsonTextarea").value = "";
      await refreshAll();
      if (res.events_added > 0) showToast(`Imported ${res.events_added} event(s) to ${res.course.code}`, "success");
    } catch (err) {
      showFormFeedback("promptFormFeedback", err.message, "error");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Import Events";
    }
  });

  // Demo & Clear
  const handleLoadDemo = async () => {
    try {
      const res = await apiJson("/api/demo/load", { method: "POST" });
      showToast(`Loaded ${res.courses_created} demo courses (${res.events_added} events)`, "success");
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    }
  };
  document.getElementById("recheckAllBtn").addEventListener("click", async () => {
    const btn = document.getElementById("recheckAllBtn");
    btn.disabled = true;
    const origHtml = btn.innerHTML;
    btn.textContent = "Checking sources…";
    try {
      const res = await apiJson("/api/recheck-all", { method: "POST" });
      if (res.courses_checked === 0) {
        showToast("No saved URL sources to re-check yet (demo courses use placeholder links).", "info");
      } else {
        showToast(
          `Checked ${res.total_sources_checked} source(s): ${res.total_changes_detected} change(s), ${res.total_events_added} new event(s)`,
          "success"
        );
      }
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  });

  document.getElementById("loadDemoBtn").addEventListener("click", handleLoadDemo);
  document.getElementById("emptyDemoBtn").addEventListener("click", handleLoadDemo);

  document.getElementById("clearAllBtn").addEventListener("click", async () => {
    if (!confirm("Remove all courses and events from Schedule Sync?")) return;
    try {
      await apiJson("/api/reset", { method: "DELETE" });
      state.visibleCourseIds.clear();
      showToast("Cleared all courses", "success");
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Export consolidated .ics (respects active filters)
  document.getElementById("exportIcsBtn").addEventListener("click", async () => {
    if (state.courses.length === 0) {
      showToast("Add a course before exporting.", "error");
      return;
    }
    const visible = getFilteredEvents();
    if (visible.length === 0) {
      showToast("No visible events match your current filters.", "error");
      return;
    }
    try {
      await exportIcsEvents({
        events: visible,
        calendarName: "Schedule Sync",
        filename: "schedule-sync.ics",
        sqliteUrl: buildFilteredExportUrl(),
      });
      showToast(`Exported ${visible.length} event(s) to .ics`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Drawer
  document.getElementById("closeDrawerBtn").addEventListener("click", closeDrawer);
  document.getElementById("drawerBackdrop").addEventListener("click", closeDrawer);
  document.getElementById("toggleEditEventBtn").addEventListener("click", () => {
    setDrawerEditMode(!state.drawerEditing);
  });
  document.getElementById("cancelEditEventBtn").addEventListener("click", () => {
    setDrawerEditMode(false);
  });

  const updateDrawerStatus = async (newStatus, toastMsg) => {
    if (!state.selectedEvent) return;
    try {
      const updated = await apiJson(`/api/events/${state.selectedEvent.id}`, {
        method: "PATCH",
        body: JSON.stringify({ review_status: newStatus }),
      });
      await refreshAll();
      if (newStatus === "dismissed") {
        closeDrawer();
      } else {
        openDrawer(updated, false);
      }
      showToast(toastMsg, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  };
  document.getElementById("drawerApproveBtn").addEventListener("click", () => {
    updateDrawerStatus("approved", "Event approved");
  });
  document.getElementById("drawerFlagBtn").addEventListener("click", () => {
    updateDrawerStatus("needs_review", "Flagged for review");
  });
  document.getElementById("drawerDismissBtn").addEventListener("click", () => {
    updateDrawerStatus("dismissed", "Event dismissed");
  });

  document.getElementById("drawerEditForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.selectedEvent) return;
    const payload = {
      title: document.getElementById("editEventTitle").value.trim(),
      course_id: Number(document.getElementById("editEventCourse").value),
      event_type: document.getElementById("editEventType").value,
      due_date: document.getElementById("editEventDate").value,
      due_time: document.getElementById("editEventTime").value || null,
      weight: document.getElementById("editEventWeight").value.trim() || null,
      confidence: document.getElementById("editEventConfidence").value,
      review_status: document.getElementById("editEventStatus").value,
      location: document.getElementById("editEventLocation").value.trim() || null,
      source_url: document.getElementById("editEventSource").value.trim() || null,
      description: document.getElementById("editEventDescription").value.trim() || null,
    };

    try {
      const updated = await apiJson(`/api/events/${state.selectedEvent.id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      await refreshAll();
      if (updated.review_status === "dismissed") {
        closeDrawer();
      } else {
        openDrawer(updated, false);
      }
      showToast("Saved event changes", "success");
    } catch (err) {
      showFormFeedback("editFormFeedback", err.message, "error");
    }
  });

  document.getElementById("downloadEventIcsBtn").addEventListener("click", async () => {
    if (!state.selectedEvent) return;
    const ev = state.selectedEvent;
    try {
      await exportIcsEvents({
        events: [ev],
        calendarName: `${ev.course_code} — ${ev.title}`,
        filename: `${ev.course_code}-${ev.title}.ics`,
        sqliteUrl: `/api/events/${ev.id}/ics`,
      });
      showToast(`Exported "${ev.title}" (.ics)`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  document.getElementById("deleteEventBtn").addEventListener("click", async () => {
    if (!state.selectedEvent) return;
    const ev = state.selectedEvent;
    try {
      await apiJson(`/api/events/${ev.id}`, { method: "DELETE" });
      closeDrawer();
      showToast(`Deleted "${ev.title}"`, "success");
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Modal
  document.getElementById("openAddModalBtn").addEventListener("click", () => openModal("batch"));
  document.getElementById("emptyAddBtn").addEventListener("click", () => openModal("batch"));
  document.getElementById("batchOpenSettingsBtn").addEventListener("click", () => {
    closeModal();
    openSettingsModal();
  });
  document.getElementById("batchOpenPromptBtn").addEventListener("click", () => setModalTab("prompt"));
  document.getElementById("closeModalBtn").addEventListener("click", closeModal);
  document.getElementById("modalBackdrop").addEventListener("click", closeModal);
  document.querySelectorAll("[data-close-modal]").forEach((b) => b.addEventListener("click", closeModal));

  document.querySelectorAll(".modal-tab").forEach((tab) => {
    tab.addEventListener("click", () => setModalTab(tab.dataset.tab));
  });

  document.getElementById("urlCourseSelect").addEventListener("change", () => toggleNewCourseFields("url"));
  document.getElementById("pdfCourseSelect").addEventListener("change", () => toggleNewCourseFields("pdf"));

  // Group / Batch Ingestion Form
  document.getElementById("batchIngestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = document.getElementById("batchUrlsTextarea").value;
    const urls = raw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!urls.length) {
      showFormFeedback("batchFormFeedback", "Please paste at least one course URL.", "error");
      return;
    }

    const submitBtn = document.getElementById("batchSubmitBtn");
    const resultsEl = document.getElementById("batchResultsList");
    submitBtn.disabled = true;
    submitBtn.textContent = `Importing ${urls.length} class${urls.length === 1 ? "" : "es"}…`;
    resultsEl.innerHTML = "";
    resultsEl.classList.add("hidden");
    showFormFeedback(
      "batchFormFeedback",
      `Scraping and extracting ${urls.length} course${urls.length === 1 ? "" : "s"}… This may take a moment.`,
      "info"
    );

    const payload = {
      urls,
      term: document.getElementById("batchTermInput").value.trim() || "Current Term",
      follow_links: document.getElementById("batchFollowLinksCheckbox").checked,
      max_linked_pages: 4,
    };

    try {
      const res = await apiJson("/api/ingest/batch", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const summaryKind =
        res.succeeded > 0 && res.failed === 0
          ? "success"
          : res.succeeded > 0
            ? "warning"
            : "error";
      showFormFeedback(
        "batchFormFeedback",
        `Imported ${res.succeeded} of ${res.results.length} class(es) — ${res.total_events_added} total event(s) added` +
          (res.failed ? ` (${res.failed} failed)` : "") +
          ".",
        summaryKind
      );

      resultsEl.innerHTML = res.results
        .map((item) => {
          if (item.ok && item.course) {
            return `
              <div class="batch-result-item ok">
                <div>
                  <strong style="color:${escapeHtml(item.course.color)}">${escapeHtml(item.course.code)}</strong>
                  — ${escapeHtml(item.course.name)}
                  <span class="muted">(${item.events_added} event${item.events_added === 1 ? "" : "s"})</span>
                </div>
                <div class="batch-result-url">${escapeHtml(item.url)}</div>
              </div>
            `;
          }
          return `
            <div class="batch-result-item err">
              <div><strong>Failed:</strong> ${escapeHtml(item.error || "Unknown error")}</div>
              <div class="batch-result-url">${escapeHtml(item.url)}</div>
            </div>
          `;
        })
        .join("");
      resultsEl.classList.remove("hidden");

      await refreshAll();
      if (res.succeeded > 0) {
        showToast(
          `Imported ${res.succeeded} class(es) (${res.total_events_added} events)`,
          "success"
        );
      }
    } catch (err) {
      const retry = isTrafficError(err)
        ? () => document.getElementById("batchIngestForm").requestSubmit()
        : null;
      showFormFeedback("batchFormFeedback", err.message, "error", retry);
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Import All Classes";
    }
  });

  // Canvas / .ics Import Form
  document.getElementById("icsSourceMode").addEventListener("change", (e) => {
    const isFile = e.target.value === "file";
    document.getElementById("icsUrlRow").classList.toggle("hidden", isFile);
    document.getElementById("icsFileRow").classList.toggle("hidden", !isFile);
  });

  document.getElementById("icsIngestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mode = document.getElementById("icsSourceMode").value;
    const term = document.getElementById("icsTermInput").value.trim() || "Current Term";
    const skipLectures = document.getElementById("icsSkipLecturesCheckbox").checked;
    const tzOffset = new Date().getTimezoneOffset();
    const submitBtn = document.getElementById("icsSubmitBtn");

    submitBtn.disabled = true;
    submitBtn.textContent = "Importing…";
    showFormFeedback("icsFormFeedback", "Fetching and parsing calendar events…", "info");

    try {
      let res;
      if (mode === "file") {
        const file = document.getElementById("icsFileInput").files[0];
        if (!file) throw new Error("Please select an .ics file first.");
        const fd = new FormData();
        fd.append("file", file);
        fd.append("term", term);
        fd.append("tz_offset_minutes", String(tzOffset));
        fd.append("skip_lectures", String(skipLectures));
        res = await apiJson("/api/ingest/ics-file", { method: "POST", body: fd });
      } else {
        const url = document.getElementById("icsUrlInput").value.trim();
        if (!url) throw new Error("Please paste a Canvas or .ics calendar feed URL.");
        res = await apiJson("/api/ingest/ics-url", {
          method: "POST",
          body: JSON.stringify({
            url,
            term,
            tz_offset_minutes: tzOffset,
            skip_lectures: skipLectures,
          }),
        });
      }

      const lines = [
        `Imported ${res.events_added} event(s) across ${res.courses.length} course(s)` +
          (res.events_skipped_duplicate ? ` (${res.events_skipped_duplicate} duplicate(s) skipped)` : "") +
          (res.courses_created ? ` • ${res.courses_created} new course(s)` : "") +
          ".",
      ];
      if (res.warnings?.length) lines.push(...res.warnings.slice(0, 3).map((w) => `Note: ${w}`));
      const kind = res.events_added > 0 ? "success" : "warning";
      showFormFeedback("icsFormFeedback", lines.join("\n"), kind);
      await refreshAll();
      if (res.events_added > 0) {
        showToast(`Imported ${res.events_added} Canvas/.ics event(s)`, "success");
      }
    } catch (err) {
      showFormFeedback("icsFormFeedback", err.message, "error");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Import Calendar";
    }
  });

  // URL Ingestion Form
  document.getElementById("urlIngestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = document.getElementById("urlTextarea").value;
    const urls = raw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!urls.length) {
      showFormFeedback("urlFormFeedback", "Please enter at least one URL.", "error");
      return;
    }

    const submitBtn = document.getElementById("urlSubmitBtn");
    submitBtn.disabled = true;
    submitBtn.textContent = "Scraping…";
    showFormFeedback("urlFormFeedback", "Fetching pages, discovering syllabi/PDFs, and extracting dates…", "info");

    const courseIdVal = document.getElementById("urlCourseSelect").value;
    const payload = {
      course_id: courseIdVal ? Number(courseIdVal) : null,
      course_code: document.getElementById("urlCourseCode").value.trim() || null,
      course_name: document.getElementById("urlCourseName").value.trim() || null,
      professor: document.getElementById("urlProfessor").value.trim(),
      color: document.getElementById("urlColor").value,
      urls,
      follow_links: document.getElementById("followLinksCheckbox").checked,
      max_linked_pages: 6,
    };

    try {
      const res = await apiJson("/api/ingest/urls", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const lines = [
        `Imported into ${res.course.code}: ${res.events_added} event(s) added` +
          (res.events_skipped_duplicate ? `, ${res.events_skipped_duplicate} duplicate(s) skipped` : ""),
        `Fetched ${res.pages_fetched} page(s) and ${res.pdfs_parsed} PDF(s).`,
      ];
      if (res.warnings && res.warnings.length) {
        lines.push(...res.warnings.slice(0, 3).map((w) => `Note: ${w}`));
      }
      const kind = res.events_added > 0 ? "success" : (res.warnings?.length ? "warning" : "info");
      showFormFeedback("urlFormFeedback", lines.join("\n"), kind);
      await refreshAll();
      if (res.events_added > 0) {
        showToast(`Added ${res.events_added} events to ${res.course.code}`, "success");
      }
    } catch (err) {
      const retry = isTrafficError(err)
        ? () => document.getElementById("urlIngestForm").requestSubmit()
        : null;
      showFormFeedback("urlFormFeedback", err.message, "error", retry);
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Scrape & Import";
    }
  });

  // PDF Dropzone + Form
  const dropzone = document.getElementById("pdfDropzone");
  const fileInput = document.getElementById("pdfFileInput");
  const dropLabel = document.getElementById("pdfDropLabel");

  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    dropLabel.textContent = file ? `Selected: ${file.name}` : "Drop a syllabus PDF here, or click to choose";
  });
  ["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, () => dropzone.classList.remove("dragover"));
  });

  document.getElementById("pdfIngestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = fileInput.files[0];
    if (!file) {
      showFormFeedback("pdfFormFeedback", "Please choose a PDF file first.", "error");
      return;
    }

    const submitBtn = document.getElementById("pdfSubmitBtn");
    submitBtn.disabled = true;
    submitBtn.textContent = "Parsing…";
    showFormFeedback("pdfFormFeedback", "Reading PDF text and extracting dated deadlines…", "info");

    const fd = new FormData();
    fd.append("file", file);
    const courseIdVal = document.getElementById("pdfCourseSelect").value;
    if (courseIdVal) fd.append("course_id", courseIdVal);
    const code = document.getElementById("pdfCourseCode").value.trim();
    const name = document.getElementById("pdfCourseName").value.trim();
    if (code) fd.append("course_code", code);
    if (name) fd.append("course_name", name);

    try {
      const res = await apiJson("/api/ingest/pdf", {
        method: "POST",
        body: fd,
      });
      const lines = [
        `Imported into ${res.course.code}: ${res.events_added} event(s) added` +
          (res.events_skipped_duplicate ? `, ${res.events_skipped_duplicate} duplicate(s) skipped` : ""),
      ];
      if (res.warnings?.length) lines.push(...res.warnings.slice(0, 3).map((w) => `Note: ${w}`));
      const kind = res.events_added > 0 ? "success" : "warning";
      showFormFeedback("pdfFormFeedback", lines.join("\n"), kind);
      await refreshAll();
    } catch (err) {
      const retry = isTrafficError(err)
        ? () => document.getElementById("pdfIngestForm").requestSubmit()
        : null;
      showFormFeedback("pdfFormFeedback", err.message, "error", retry);
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Parse & Import PDF";
    }
  });

  // Manual Event Form
  document.getElementById("manualDate").value = toISODate(new Date());
  document.getElementById("manualEventForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const courseIdVal = document.getElementById("manualCourseSelect").value;
    if (!courseIdVal) {
      showFormFeedback("manualFormFeedback", "Create or import a course first.", "error");
      return;
    }

    const payload = {
      course_id: Number(courseIdVal),
      title: document.getElementById("manualTitle").value.trim(),
      event_type: document.getElementById("manualType").value,
      weight: document.getElementById("manualWeight").value.trim() || null,
      due_date: document.getElementById("manualDate").value,
      due_time: document.getElementById("manualTime").value || null,
      location: document.getElementById("manualLocation").value.trim() || null,
      description: document.getElementById("manualDescription").value.trim() || null,
    };

    try {
      await apiJson("/api/events", { method: "POST", body: JSON.stringify(payload) });
      showToast(`Added "${payload.title}"`, "success");
      document.getElementById("manualTitle").value = "";
      document.getElementById("manualDescription").value = "";
      closeModal();
      await refreshAll();
    } catch (err) {
      showFormFeedback("manualFormFeedback", err.message, "error");
    }
  });

  // Keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    const inInput = tag === "input" || tag === "textarea" || tag === "select";

    if (e.key === "Escape") {
      closeModal();
      closeDrawer();
      closeSettingsModal();
      return;
    }
    if (inInput) return;

    if (e.key === "t" || e.key === "T") {
      state.anchorDate = new Date();
      renderActiveView();
    } else if (e.key === "ArrowLeft") {
      document.getElementById("prevBtn").click();
    } else if (e.key === "ArrowRight") {
      document.getElementById("nextBtn").click();
    }
  });
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  try {
    await refreshAll();
  } catch (err) {
    showToast(`Failed to load schedule: ${err.message}`, "error");
  }
});
