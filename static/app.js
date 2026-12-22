/* Schedule Max — Consolidated Calendar & Agenda Frontend */

const state = {
  courses: [],
  events: [],
  dismissedEvents: [],
  status: null,
  view: "month", // "month" | "week" | "agenda" | "review"
  anchorDate: new Date(),
  visibleCourseIds: new Set(),
  activeTypes: new Set(["exam", "hw", "quiz", "project", "other"]),
  searchQuery: "",
  selectedEvent: null,
  drawerEditing: false,
  bannerDismissed: false,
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

function triggerDownload(url) {
  const link = document.createElement("a");
  link.href = url;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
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

async function apiJson(url, options = {}) {
  const resp = await fetch(url, {
    headers: options.body && !(options.body instanceof FormData)
      ? { "Content-Type": "application/json", ...(options.headers || {}) }
      : options.headers,
    ...options,
  });
  let data = null;
  const ct = resp.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    data = await resp.json();
  }
  if (!resp.ok) {
    const detail = (data && data.detail) || `Request failed (${resp.status})`;
    throw new Error(detail);
  }
  return data;
}

async function refreshAll() {
  const [status, courses, allEvents] = await Promise.all([
    apiJson("/api/status"),
    apiJson("/api/courses"),
    apiJson("/api/events?include_dismissed=true"),
  ]);

  const previousCourseIds = new Set(state.courses.map((c) => c.id));
  state.status = status;
  state.courses = courses;
  state.events = allEvents.filter((ev) => ev.review_status !== "dismissed");
  state.dismissedEvents = allEvents.filter((ev) => ev.review_status === "dismissed");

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
  if (s.llm_configured) {
    pill.classList.add("ready");
    label.textContent = `AI: ${s.llm_provider}`;
    pill.title = `Active extractor: ${s.llm_provider} (${s.llm_model})`;
  } else {
    pill.classList.add("missing");
    label.textContent = "AI key needed";
    pill.title = "Add GEMINI_API_KEY or OPENAI_API_KEY to .env for auto-scraping.";
  }

  const banner = document.getElementById("llmBanner");
  banner.classList.toggle("hidden", s.llm_configured || state.bannerDismissed);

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

  listEl.querySelectorAll("[data-export-course]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.exportCourse);
      const course = state.courses.find((c) => c.id === id);
      triggerDownload(`/api/export/ics?course_ids=${id}`);
      if (course) showToast(`Exported ${course.code} (.ics)`, "success");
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

  const optionsHtml = state.courses
    .map((c) => `<option value="${c.id}">${escapeHtml(c.code)} — ${escapeHtml(c.name)}</option>`)
    .join("");

  const prevUrl = urlSel.value;
  const prevPdf = pdfSel.value;
  const prevMan = manSel.value;
  const prevEdit = editSel ? editSel.value : "";

  urlSel.innerHTML = `<option value="">+ Create new course automatically</option>${optionsHtml}`;
  pdfSel.innerHTML = `<option value="">+ Create new course automatically</option>${optionsHtml}`;
  manSel.innerHTML = optionsHtml || `<option value="">Add a course first</option>`;
  if (editSel) editSel.innerHTML = optionsHtml;

  if (prevUrl) urlSel.value = prevUrl;
  if (prevPdf) pdfSel.value = prevPdf;
  if (prevMan) manSel.value = prevMan;
  if (editSel && prevEdit) editSel.value = prevEdit;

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
      <div class="day-cell ${isOtherMonth ? "other-month" : ""} ${isToday ? "today" : ""}">
        <div class="day-header">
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
  container.querySelectorAll("[data-jump-agenda]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setView("agenda");
    });
  });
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
      <div class="week-col ${isToday ? "today" : ""}">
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

  container.innerHTML = headerHtml + pendingHtml + dismissedHtml;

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

function openModal(initialTab = "url") {
  document.getElementById("modalBackdrop").classList.remove("hidden");
  document.getElementById("addModal").classList.remove("hidden");
  setModalTab(initialTab);
  clearFormFeedback();
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.add("hidden");
  document.getElementById("addModal").classList.add("hidden");
}

function setModalTab(tabName) {
  document.querySelectorAll(".modal-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.panel !== tabName);
  });
}

function showFormFeedback(id, message, kind = "info") {
  const el = document.getElementById(id);
  el.className = `form-feedback ${kind}`;
  el.textContent = message;
  el.classList.remove("hidden");
}

function clearFormFeedback() {
  ["urlFormFeedback", "pdfFormFeedback", "manualFormFeedback"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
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

  // Banner dismiss
  document.getElementById("bannerDismissBtn").addEventListener("click", () => {
    state.bannerDismissed = true;
    document.getElementById("llmBanner").classList.add("hidden");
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
  document.getElementById("loadDemoBtn").addEventListener("click", handleLoadDemo);
  document.getElementById("emptyDemoBtn").addEventListener("click", handleLoadDemo);

  document.getElementById("clearAllBtn").addEventListener("click", async () => {
    if (!confirm("Remove all courses and events from Schedule Max?")) return;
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
  document.getElementById("exportIcsBtn").addEventListener("click", () => {
    if (state.courses.length === 0) {
      showToast("Add courses or load the demo term before exporting.", "error");
      return;
    }
    const visible = getFilteredEvents();
    if (visible.length === 0) {
      showToast("No visible events match your current filters.", "error");
      return;
    }
    triggerDownload(buildFilteredExportUrl());
    showToast(`Exported ${visible.length} event(s) to .ics`, "success");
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

  document.getElementById("downloadEventIcsBtn").addEventListener("click", () => {
    if (!state.selectedEvent) return;
    triggerDownload(`/api/events/${state.selectedEvent.id}/ics`);
    showToast(`Exported "${state.selectedEvent.title}" (.ics)`, "success");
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
  document.getElementById("openAddModalBtn").addEventListener("click", () => openModal("url"));
  document.getElementById("emptyAddBtn").addEventListener("click", () => openModal("url"));
  document.getElementById("closeModalBtn").addEventListener("click", closeModal);
  document.getElementById("modalBackdrop").addEventListener("click", closeModal);
  document.querySelectorAll("[data-close-modal]").forEach((b) => b.addEventListener("click", closeModal));

  document.querySelectorAll(".modal-tab").forEach((tab) => {
    tab.addEventListener("click", () => setModalTab(tab.dataset.tab));
  });

  document.getElementById("urlCourseSelect").addEventListener("change", () => toggleNewCourseFields("url"));
  document.getElementById("pdfCourseSelect").addEventListener("change", () => toggleNewCourseFields("pdf"));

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
      showFormFeedback("urlFormFeedback", err.message, "error");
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
      showFormFeedback("pdfFormFeedback", err.message, "error");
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
      showFormFeedback("manualFormFeedback", "Create or import a course first (or load the demo term).", "error");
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
