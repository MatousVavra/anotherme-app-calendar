/* AnotherMe Calendar shell. All untrusted text is rendered with textContent, never innerHTML. */
"use strict";

const state = {
  view: "week",
  anchor: new Date(),
  query: "",
  events: [],
  pendingMove: null,
};

const byId = (id) => document.getElementById(id);

function element(tag, attributes = {}, children = []) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "text") node.textContent = value;
    else if (name === "class") node.className = value;
    else node.setAttribute(name, value);
  }
  for (const child of children) node.append(child);
  return node;
}

function apiUrl(path) {
  return new URL(path, document.baseURI);
}

let csrfToken = null;

function coreBase() {
  // Core serves the app at /apps/<id>/; the CSRF token lives on Core's own API.
  const marker = window.location.pathname.indexOf("/apps/");
  return marker > 0 ? window.location.pathname.slice(0, marker + 1) : "/";
}

async function csrfTokenValue() {
  if (csrfToken) return csrfToken;
  const core = new URL(coreBase(), window.location.origin);
  const response = await fetch(new URL("api/v1/auth/session", core), {
    credentials: "same-origin",
  });
  if (!response.ok) throw new Error("The Core session is not available.");
  const body = await response.json();
  csrfToken = body.csrf_token;
  return csrfToken;
}

async function request(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = headers["Content-Type"] || "application/json";
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = await csrfTokenValue();
  }
  const response = await fetch(apiUrl(path), { ...options, headers });
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail = body && body.detail;
    const message =
      typeof detail === "string"
        ? detail
        : detail && detail.message
          ? detail.message
          : `Request failed (${response.status})`;
    const consequences = detail && detail.consequences ? detail.consequences : [];
    throw Object.assign(new Error(message), { consequences, status: response.status });
  }
  return body;
}

function setStatus(message) {
  byId("status").textContent = message || "";
}

function startOfDay(value) {
  const day = new Date(value);
  day.setHours(0, 0, 0, 0);
  return day;
}

function addDays(value, days) {
  const copy = new Date(value);
  copy.setDate(copy.getDate() + days);
  return copy;
}

function startOfWeek(value) {
  const day = startOfDay(value);
  const weekday = (day.getDay() + 6) % 7;
  return addDays(day, -weekday);
}

function visibleRange() {
  const anchor = startOfDay(state.anchor);
  if (state.view === "day") return [anchor, addDays(anchor, 1)];
  if (state.view === "week") {
    const start = startOfWeek(anchor);
    return [start, addDays(start, 7)];
  }
  if (state.view === "month") {
    const start = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
    return [start, new Date(anchor.getFullYear(), anchor.getMonth() + 1, 1)];
  }
  return [anchor, addDays(anchor, 30)];
}

function formatTime(value, allDay) {
  if (allDay) return "All day";
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function eventButton(event) {
  // No aria-label: the visible text is the accessible name (axe label-content-name-mismatch).
  const button = element("button", {
    type: "button",
    class: `event status-${event.status}`,
  });
  button.append(
    element("span", { class: "event-time", text: formatTime(event.start_at, event.all_day) }),
    element("span", { class: "event-title", text: event.title }),
    element("span", { class: "event-importance", text: `!${event.importance}` }),
  );
  if (event.status !== "confirmed") {
    button.append(element("span", { class: "event-status", text: event.status }));
  }
  button.addEventListener("click", () => openEditor(event));
  return button;
}

function render() {
  const container = byId("view");
  container.replaceChildren();
  if (state.events.length === 0) {
    container.append(element("p", { class: "empty", text: "Nothing here yet." }));
    return;
  }
  const groups = new Map();
  for (const event of state.events) {
    const key = startOfDay(event.start_at).toDateString();
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  for (const [day, events] of groups) {
    const section = element("section", { class: "day" });
    section.append(element("h2", { text: day }));
    for (const event of events) section.append(eventButton(event));
    container.append(section);
  }
}

async function load() {
  const [start, end] = visibleRange();
  const params = new URLSearchParams({
    start: start.toISOString(),
    end: end.toISOString(),
    limit: "200",
  });
  if (state.query) params.set("q", state.query);
  try {
    const body = await request(`api/v1/events?${params}`);
    state.events = body.items;
    setStatus(`${body.total} event(s)`);
    render();
  } catch (error) {
    setStatus(error.message);
  }
}

function setView(view) {
  state.view = view;
  for (const button of document.querySelectorAll("[data-view]")) {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  load();
}

function localInputValue(value) {
  if (!value) return "";
  const date = new Date(value);
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

function isoFromInput(value) {
  return value ? new Date(value).toISOString() : "";
}

function fillEditor(event) {
  const fields = {
    "event-id": event ? event.id : "",
    title: event ? event.title : "",
    description: event ? event.description : "",
    location: event ? event.location : "",
    start_at: localInputValue(event ? event.start_at : new Date().toISOString()),
    end_at: localInputValue(
      event ? event.end_at : new Date(Date.now() + 3600000).toISOString(),
    ),
    all_day: event ? event.all_day : false,
    timezone: event ? event.timezone : "UTC",
    status: event ? event.status : "confirmed",
    importance: event ? String(event.importance) : "3",
    timing: event ? event.timing : "fixed",
    hard_deadline_at: localInputValue(event ? event.hard_deadline_at : ""),
    rrule: event && event.rrule ? event.rrule : "",
    reminders: event ? (event.reminders || []).join(", ") : "",
    scheduling_notes: event ? event.scheduling_notes : "",
    source_app: event && event.related_sources[0] ? event.related_sources[0].app_id : "",
    source_record: event && event.related_sources[0] ? event.related_sources[0].record_id : "",
    source_label: event && event.related_sources[0] ? event.related_sources[0].label || "" : "",
    person_name: event && event.related_people[0] ? event.related_people[0].name : "",
    person_contact: event && event.related_people[0] ? event.related_people[0].contact_id || "" : "",
  };
  for (const [id, value] of Object.entries(fields)) byId(id).value = value;
  byId("reschedulable").checked = event ? event.reschedulable : true;
  byId("all_day").checked = event ? event.all_day : false;
  byId("cancel-event").hidden = !event;
  byId("consequences").hidden = true;
  byId("consequence-list").replaceChildren();
  state.pendingMove = null;
}

function openEditor(event) {
  fillEditor(event);
  byId("editor-title").textContent = event ? "Edit event" : "New event";
  byId("editor").showModal();
}

function editorPayload() {
  const reminders = byId("reminders")
    .value.split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map(Number);
  const sources = byId("source_app").value
    ? [
        {
          app_id: byId("source_app").value,
          record_id: byId("source_record").value || "unknown",
          label: byId("source_label").value || null,
        },
      ]
    : [];
  const people = byId("person_name").value
    ? [
        {
          name: byId("person_name").value,
          contact_id: byId("person_contact").value || null,
        },
      ]
    : [];
  return {
    title: byId("title").value,
    description: byId("description").value,
    location: byId("location").value,
    start_at: isoFromInput(byId("start_at").value),
    end_at: isoFromInput(byId("end_at").value),
    all_day: byId("all_day").checked,
    timezone: byId("timezone").value || "UTC",
    status: byId("status").value,
    reminders,
    importance: Number(byId("importance").value || 3),
    hard_deadline_at: byId("hard_deadline_at").value
      ? isoFromInput(byId("hard_deadline_at").value)
      : null,
    timing: byId("timing").value,
    reschedulable: byId("reschedulable").checked,
    scheduling_notes: byId("scheduling_notes").value,
    rrule: byId("rrule").value || null,
    related_sources: sources,
    related_people: people,
  };
}

async function save(event) {
  event.preventDefault();
  const payload = editorPayload();
  const id = byId("event-id").value;
  try {
    if (!id) {
      await request("api/v1/events", { method: "POST", body: JSON.stringify(payload) });
    } else if (state.pendingMove) {
      await request(`api/v1/events/${id}/reschedule`, {
        method: "POST",
        body: JSON.stringify({
          new_start_at: payload.start_at,
          new_end_at: payload.end_at,
          confirmed_consequences: true,
        }),
      });
      const { start_at: _start, end_at: _end, ...fields } = payload;
      await request(`api/v1/events/${id}`, {
        method: "PATCH",
        body: JSON.stringify(fields),
      });
    } else {
      const preview = await request(`api/v1/events/${id}/reschedule/preview`, {
        method: "POST",
        body: JSON.stringify({ new_start_at: payload.start_at, new_end_at: payload.end_at }),
      });
      if (preview.requires_confirmation) {
        state.pendingMove = true;
        byId("consequences").hidden = false;
        const list = byId("consequence-list");
        list.replaceChildren();
        for (const line of preview.consequences) {
          list.append(element("li", { text: line }));
        }
        for (const conflict of preview.conflicts) {
          list.append(element("li", { text: `Conflict: ${conflict.title}` }));
        }
        setStatus("Confirm the consequences before saving.");
        return;
      }
      const { start_at: _movedStart, end_at: _movedEnd, ...fields } = payload;
      await request(`api/v1/events/${id}`, {
        method: "PATCH",
        body: JSON.stringify(fields),
      });
    }
    byId("editor").close();
    setStatus("Saved.");
    await load();
  } catch (error) {
    setStatus(error.message);
  }
}

async function cancelEvent() {
  const id = byId("event-id").value;
  if (!id) return;
  try {
    await request(`api/v1/events/${id}`, { method: "DELETE" });
    byId("editor").close();
    setStatus("Event cancelled (kept in history).");
    await load();
  } catch (error) {
    setStatus(error.message);
  }
}

async function importFile(event) {
  event.preventDefault();
  const file = byId("import-file").files[0];
  if (!file) return;
  const text = await file.text();
  const isIcs = file.name.toLowerCase().endsWith(".ics");
  try {
    const body = await request(isIcs ? "api/v1/import/ics" : "api/v1/import/json", {
      method: "POST",
      headers: { "Content-Type": isIcs ? "text/calendar" : "application/json" },
      body: text,
    });
    setStatus(`Imported ${body.imported}, skipped ${body.skipped}.`);
    await load();
  } catch (error) {
    setStatus(error.message);
  }
}

byId("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  state.query = byId("search").value;
  load();
});
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => setView(button.dataset.view));
}
byId("previous").addEventListener("click", () => {
  const step = state.view === "day" ? -1 : state.view === "month" ? -31 : -7;
  state.anchor = addDays(state.anchor, step);
  load();
});
byId("next").addEventListener("click", () => {
  const step = state.view === "day" ? 1 : state.view === "month" ? 31 : 7;
  state.anchor = addDays(state.anchor, step);
  load();
});
byId("today").addEventListener("click", () => {
  state.anchor = new Date();
  load();
});
byId("new-event").addEventListener("click", () => openEditor(null));
byId("close-editor").addEventListener("click", () => byId("editor").close());
byId("cancel-event").addEventListener("click", cancelEvent);
byId("event-form").addEventListener("submit", save);
byId("import-form").addEventListener("submit", importFile);

load();
