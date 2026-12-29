/* Browser-only localStorage store adapter for stateless public deployment (STORAGE_MODE=browser). */

(function () {
  const STORE_KEY = "schedule-max-store-v1";
  const COURSE_PALETTE = [
    "#166534",
    "#0891b2",
    "#2563eb",
    "#d97706",
    "#e11d48",
    "#0f766e",
    "#475569",
    "#db2777",
  ];

  function nowIso() {
    return new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00");
  }

  function todayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function addDaysIso(days) {
    const d = new Date();
    d.setDate(d.getDate() + days);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function normTitle(title) {
    return String(title || "")
      .trim()
      .toLowerCase()
      .replace(/\s+/g, " ")
      .replace(/[^a-z0-9 ]/g, "");
  }

  function makeFingerprint(courseId, title, dueDate, eventType) {
    return `${courseId}|${String(eventType || "other").toLowerCase()}|${String(dueDate || "").trim()}|${normTitle(title)}`;
  }

  function deriveCourseLabelFromUrl(url) {
    try {
      const parsed = new URL(/^https?:\/\//i.test(url) ? url : `https://${url}`);
      const parts = parsed.pathname.split("/").filter(Boolean);
      const raw = parts.length ? parts[parts.length - 1] : parsed.hostname;
      const slug = raw.replace(/\.(html|pdf)$/i, "").replace(/[_-]+/g, " ").trim();
      return {
        code: (slug.toUpperCase().slice(0, 16) || "COURSE").trim(),
        name: (slug.replace(/\b\w/g, (c) => c.toUpperCase()).slice(0, 80) || "Imported Course").trim(),
      };
    } catch {
      return { code: "COURSE", name: "Imported Course" };
    }
  }

  function emptyStore() {
    return {
      nextId: { course: 1, source: 1, event: 1, change: 1 },
      courses: [],
      sources: [],
      events: [],
      changes: [],
    };
  }

  function load() {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (!raw) return emptyStore();
      const parsed = JSON.parse(raw);
      if (parsed && Array.isArray(parsed.courses) && Array.isArray(parsed.events)) {
        return {
          nextId: parsed.nextId || { course: 1, source: 1, event: 1, change: 1 },
          courses: parsed.courses,
          sources: parsed.sources || [],
          events: parsed.events,
          changes: parsed.changes || [],
        };
      }
    } catch {
      // ignore corrupt storage
    }
    return emptyStore();
  }

  function save(store) {
    localStorage.setItem(STORE_KEY, JSON.stringify(store));
  }

  function enrichCourse(store, c) {
    const today = todayIso();
    const activeEvents = store.events.filter(
      (e) => e.course_id === c.id && e.review_status !== "dismissed"
    );
    const sources = store.sources
      .filter((s) => s.course_id === c.id)
      .map((s) => ({
        ...s,
        event_count: activeEvents.filter((e) => e.source_id === s.id).length,
      }))
      .sort((a, b) => b.id - a.id);
    return {
      ...c,
      event_count: activeEvents.length,
      upcoming_count: activeEvents.filter((e) => e.due_date >= today).length,
      sources,
    };
  }

  function enrichEvent(store, ev) {
    const c = store.courses.find((x) => x.id === ev.course_id);
    return {
      ...ev,
      course_code: c ? c.code : "COURSE",
      course_name: c ? c.name : "Unknown Course",
      course_color: c ? c.color : "#166534",
      professor: c ? c.professor || "" : "",
    };
  }

  function getStats(serverStatus) {
    const store = load();
    const today = todayIso();
    const weekEnd = addDaysIso(7);
    const active = store.events.filter((e) => e.review_status !== "dismissed");
    return {
      ...serverStatus,
      total_courses: store.courses.length,
      total_events: active.length,
      upcoming_exams: active.filter((e) => e.event_type === "exam" && e.due_date >= today).length,
      due_this_week: active.filter((e) => e.due_date >= today && e.due_date <= weekEnd).length,
      needs_review_count: store.events.filter((e) => e.review_status === "needs_review").length,
      recent_changes_count: store.changes.length,
    };
  }

  function listCourses() {
    const store = load();
    return store.courses
      .map((c) => enrichCourse(store, c))
      .sort((a, b) => a.code.localeCompare(b.code) || a.id - b.id);
  }

  function createCourse(store, { code, name, professor = "", color = null, term = "Current Term" }) {
    const chosenColor = color || COURSE_PALETTE[store.courses.length % COURSE_PALETTE.length];
    const course = {
      id: store.nextId.course++,
      code: String(code || "COURSE").trim(),
      name: String(name || "Imported Course").trim(),
      professor: String(professor || "").trim(),
      color: chosenColor,
      term: String(term || "Current Term").trim(),
      created_at: nowIso(),
    };
    store.courses.push(course);
    return course;
  }

  function deleteCourse(courseId) {
    const store = load();
    const before = store.courses.length;
    const removedEventIds = new Set(
      store.events.filter((e) => e.course_id === courseId).map((e) => e.id)
    );
    store.courses = store.courses.filter((c) => c.id !== courseId);
    store.sources = store.sources.filter((s) => s.course_id !== courseId);
    store.events = store.events.filter((e) => e.course_id !== courseId);
    store.changes = store.changes.filter((ch) => !removedEventIds.has(ch.event_id));
    save(store);
    return { deleted: store.courses.length < before, course_id: courseId };
  }

  function recordSource(store, courseId, s) {
    const src = {
      id: store.nextId.source++,
      course_id: courseId,
      source_type: s.source_type || "url",
      url: s.url || null,
      filename: s.filename || null,
      content_hash: s.content_hash || null,
      last_fetched_at: nowIso(),
      last_status: s.last_status || "ok",
      last_error: s.last_error || null,
    };
    store.sources.push(src);
    return src;
  }

  function insertEvents(store, courseId, items, sourceId = null) {
    const existingFps = new Set(store.events.map((e) => e.fingerprint));
    const ts = nowIso();
    let added = 0;
    let skipped = 0;
    for (const raw of items) {
      const eventType = raw.event_type || "other";
      const fp = makeFingerprint(courseId, raw.title, raw.due_date, eventType);
      if (existingFps.has(fp)) {
        skipped++;
        continue;
      }
      existingFps.add(fp);
      store.events.push({
        id: store.nextId.event++,
        course_id: courseId,
        source_id: sourceId,
        title: String(raw.title || "").trim(),
        event_type: eventType,
        due_date: raw.due_date,
        due_time: raw.due_time || null,
        end_date: raw.end_date || null,
        location: raw.location || null,
        weight: raw.weight || null,
        description: raw.description || null,
        source_url: raw.source_url || null,
        confidence: raw.confidence || "medium",
        review_status:
          raw.review_status || (raw.confidence === "high" ? "approved" : "needs_review"),
        fingerprint: fp,
        created_at: ts,
        updated_at: ts,
      });
      added++;
    }
    return { added, skipped };
  }

  function listEvents({ includeDismissed = false } = {}) {
    const store = load();
    return store.events
      .filter((e) => includeDismissed || e.review_status !== "dismissed")
      .map((e) => enrichEvent(store, e))
      .sort((a, b) => {
        if (a.due_date !== b.due_date) return a.due_date.localeCompare(b.due_date);
        const ta = a.due_time || "23:59";
        const tb = b.due_time || "23:59";
        if (ta !== tb) return ta.localeCompare(tb);
        return a.course_code.localeCompare(b.course_code);
      });
  }

  function createEvent(payload) {
    const store = load();
    const course = store.courses.find((c) => c.id === Number(payload.course_id));
    if (!course) throw new Error("Course not found.");
    const src = recordSource(store, course.id, { source_type: "manual", last_status: "ok" });
    const { added } = insertEvents(
      store,
      course.id,
      [{ ...payload, confidence: "high", review_status: "approved" }],
      src.id
    );
    if (added === 0) throw new Error("An identical event already exists for this course.");
    save(store);
    return enrichEvent(store, store.events[store.events.length - 1]);
  }

  function updateEvent(eventId, updates) {
    const store = load();
    const idx = store.events.findIndex((e) => e.id === eventId);
    if (idx === -1) throw new Error("Event not found.");
    const existing = store.events[idx];
    const clean = { ...updates };
    ["due_time", "end_date", "location", "weight", "description", "source_url"].forEach((k) => {
      if (k in clean && typeof clean[k] === "string") {
        clean[k] = clean[k].trim() || null;
      }
    });
    const merged = { ...existing, ...clean };
    const newFp = makeFingerprint(merged.course_id, merged.title, merged.due_date, merged.event_type);
    const conflict = store.events.some((e) => e.id !== eventId && e.fingerprint === newFp);
    if (conflict) {
      throw new Error("Another event with the same course, type, title, and date already exists.");
    }
    merged.fingerprint = newFp;
    merged.updated_at = nowIso();
    store.events[idx] = merged;
    save(store);
    return enrichEvent(store, merged);
  }

  function approveAll() {
    const store = load();
    let count = 0;
    const ts = nowIso();
    for (const ev of store.events) {
      if (ev.review_status === "needs_review") {
        ev.review_status = "approved";
        ev.updated_at = ts;
        count++;
      }
    }
    save(store);
    return { approved_count: count };
  }

  function deleteEvent(eventId) {
    const store = load();
    store.events = store.events.filter((e) => e.id !== eventId);
    store.changes = store.changes.filter((ch) => ch.event_id !== eventId);
    save(store);
    return { deleted: true, event_id: eventId };
  }

  function listChanges(limit = 50) {
    const store = load();
    return store.changes
      .slice()
      .sort((a, b) => b.id - a.id)
      .slice(0, limit)
      .map((ch) => {
        const ev = store.events.find((e) => e.id === ch.event_id);
        const c = ev ? store.courses.find((x) => x.id === ev.course_id) : null;
        return {
          ...ch,
          course_id: ev ? ev.course_id : 0,
          course_code: c ? c.code : "COURSE",
          course_color: c ? c.color : "#166534",
          event_title: ev ? ev.title : "Deleted Event",
          event_type: ev ? ev.event_type : "other",
        };
      });
  }

  function deleteChange(changeId) {
    const store = load();
    store.changes = store.changes.filter((c) => c.id !== changeId);
    save(store);
    return { deleted: true, change_id: changeId };
  }

  function resetAll() {
    save(emptyStore());
    return { reset: true };
  }

  function applyStatelessIngest(meta, statelessRes) {
    const store = load();
    let course;
    if (meta.course_id) {
      course = store.courses.find((c) => c.id === Number(meta.course_id));
      if (!course) throw new Error("Target course not found.");
    } else {
      const firstUrl = (statelessRes.sources && statelessRes.sources.find((s) => s.url)?.url) || "";
      const fallback = firstUrl ? deriveCourseLabelFromUrl(firstUrl) : { code: "COURSE", name: "Imported Course" };
      course = createCourse(store, {
        code: meta.course_code || statelessRes.course_code_hint || fallback.code,
        name: meta.course_name || statelessRes.course_name_hint || fallback.name,
        professor: meta.professor || statelessRes.professor_hint || "",
        color: meta.color || null,
        term: meta.term || "Current Term",
      });
    }

    let primarySid = null;
    const sidByUrl = {};
    for (const s of statelessRes.sources || []) {
      const rec = recordSource(store, course.id, s);
      if (primarySid === null) primarySid = rec.id;
      if (s.url) sidByUrl[s.url] = rec.id;
    }

    let eventsAdded = 0;
    let eventsSkipped = 0;
    for (const ev of statelessRes.events || []) {
      const sid = (ev.source_url && sidByUrl[ev.source_url]) || primarySid;
      const { added, skipped } = insertEvents(store, course.id, [ev], sid);
      eventsAdded += added;
      eventsSkipped += skipped;
    }

    save(store);
    return {
      course: enrichCourse(store, course),
      pages_fetched: statelessRes.pages_fetched || 0,
      pdfs_parsed: statelessRes.pdfs_parsed || 0,
      events_added: eventsAdded,
      events_skipped_duplicate: eventsSkipped,
      discovered_urls: statelessRes.discovered_urls || [],
      warnings: statelessRes.warnings || [],
      llm_provider_used: statelessRes.llm_provider_used || null,
    };
  }

  function applyDemoPayload(demoPayload) {
    const store = load();
    let coursesCreated = 0;
    let eventsAdded = 0;
    for (const cdata of demoPayload.courses || []) {
      const course = createCourse(store, {
        code: cdata.code,
        name: cdata.name,
        professor: cdata.professor,
        color: cdata.color,
        term: demoPayload.term,
      });
      const src = recordSource(store, course.id, {
        source_type: "url",
        url: cdata.source_url,
        last_status: "demo",
      });
      const enriched = (cdata.events || []).map((ev) => ({
        ...ev,
        source_url: cdata.source_url,
        review_status: ev.confidence === "low" ? "needs_review" : "approved",
      }));
      const { added } = insertEvents(store, course.id, enriched, src.id);
      coursesCreated++;
      eventsAdded += added;
    }
    save(store);
    return { courses_created: coursesCreated, events_added: eventsAdded };
  }

  function getRecheckableSources(courseId) {
    const store = load();
    const byUrl = new Map();
    for (const s of store.sources) {
      if (s.course_id === courseId && s.url && s.url.trim() && s.last_status !== "demo") {
        byUrl.set(s.url, { url: s.url, content_hash: s.content_hash || null });
      }
    }
    return [...byUrl.values()];
  }

  function applyRecheckResult(courseId, recheckRes) {
    const store = load();
    const course = store.courses.find((c) => c.id === courseId);
    if (!course) throw new Error("Course not found.");

    // Update saved source hashes & timestamps
    for (const upd of recheckRes.updated_sources || []) {
      const existing = store.sources
        .slice()
        .reverse()
        .find((s) => s.course_id === courseId && s.url === upd.url);
      if (existing) {
        existing.content_hash = upd.content_hash || existing.content_hash;
        existing.last_status = upd.last_status || "ok";
        existing.last_fetched_at = nowIso();
      } else {
        recordSource(store, courseId, upd);
      }
    }

    const courseEvents = store.events.filter((e) => e.course_id === courseId);
    const byFp = new Map(courseEvents.map((e) => [e.fingerprint, e]));
    const byTitleType = new Map();
    for (const ev of courseEvents) {
      const k = `${ev.event_type}|${normTitle(ev.title)}`;
      if (!byTitleType.has(k)) byTitleType.set(k, []);
      byTitleType.get(k).push(ev);
    }

    const matchedIds = new Set();
    let eventsAdded = 0;
    let eventsUpdated = 0;
    let changesDetected = 0;
    const tracked = ["due_date", "due_time", "location", "weight"];

    for (const raw of recheckRes.events || []) {
      const eventType = raw.event_type || "other";
      const fp = makeFingerprint(courseId, raw.title, raw.due_date, eventType);
      const k = `${eventType}|${normTitle(raw.title)}`;

      let match = byFp.get(fp) || null;
      if (!match) {
        const candidates = (byTitleType.get(k) || []).filter((c) => !matchedIds.has(c.id));
        if (candidates.length === 1) match = candidates[0];
      }

      if (match) {
        matchedIds.add(match.id);
        if (match.review_status === "dismissed") continue;

        const diffs = [];
        for (const field of tracked) {
          const oldV = match[field] ? String(match[field]).trim() : null;
          const newV = raw[field] ? String(raw[field]).trim() : null;
          if (newV === null && oldV !== null && field !== "due_date") continue;
          if (oldV !== newV) {
            diffs.push({ field, oldV, newV });
            match[field] = newV;
          }
        }
        if (diffs.length) {
          const nextFp = makeFingerprint(courseId, match.title, match.due_date, match.event_type);
          const conflict = store.events.some((e) => e.id !== match.id && e.fingerprint === nextFp);
          if (!conflict) {
            match.fingerprint = nextFp;
            match.review_status = "needs_review";
            match.updated_at = nowIso();
            byFp.set(nextFp, match);
            for (const d of diffs) {
              store.changes.push({
                id: store.nextId.change++,
                event_id: match.id,
                field_name: d.field,
                old_value: d.oldV,
                new_value: d.newV,
                detected_at: nowIso(),
              });
              changesDetected++;
            }
            eventsUpdated++;
          }
        }
      } else {
        const { added } = insertEvents(store, courseId, [raw], null);
        if (added) eventsAdded++;
      }
    }

    save(store);
    return {
      course_id: courseId,
      course_code: course.code,
      sources_checked: recheckRes.sources_checked || 0,
      sources_unchanged: recheckRes.sources_unchanged || 0,
      sources_changed: recheckRes.sources_changed || 0,
      events_added: eventsAdded,
      events_updated: eventsUpdated,
      changes_detected: changesDetected,
      warnings: recheckRes.warnings || [],
    };
  }

  function applyIcsImport(term, preview) {
    const store = load();
    const byCode = new Map(store.courses.map((c) => [c.code.trim().toUpperCase(), c]));
    let coursesCreated = 0;
    let coursesUpdated = 0;
    let eventsAdded = 0;
    let eventsSkipped = 0;
    const touched = [];

    for (const group of preview.courses || []) {
      const key = String(group.course_code || "CANVAS").trim().toUpperCase();
      let course = byCode.get(key);
      if (!course) {
        course = createCourse(store, {
          code: group.course_code,
          name: group.course_name,
          professor: "",
          term: term || "Current Term",
        });
        byCode.set(key, course);
        coursesCreated++;
      } else {
        coursesUpdated++;
      }

      const src = recordSource(store, course.id, {
        source_type: preview.source_url ? "url" : "manual",
        url: preview.source_url || null,
        filename: preview.filename || null,
        content_hash: preview.content_hash || null,
        last_status: "ics_import",
      });
      const items = (group.events || []).map((ev) => ({ ...ev, review_status: "approved" }));
      const { added, skipped } = insertEvents(store, course.id, items, src.id);
      eventsAdded += added;
      eventsSkipped += skipped;
      touched.push(enrichCourse(store, course));
    }

    save(store);
    return {
      courses_created: coursesCreated,
      courses_updated: coursesUpdated,
      events_added: eventsAdded,
      events_skipped_duplicate: eventsSkipped,
      skipped_routine: preview.skipped_events || 0,
      courses: touched,
      warnings: preview.warnings || [],
    };
  }

  window.LocalStore = {
    getStats,
    listCourses,
    deleteCourse,
    listEvents,
    createEvent,
    updateEvent,
    approveAll,
    deleteEvent,
    listChanges,
    deleteChange,
    resetAll,
    applyStatelessIngest,
    applyIcsImport,
    applyDemoPayload,
    getRecheckableSources,
    applyRecheckResult,
  };
})();
