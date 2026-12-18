/* AnotherMe Calendar shell. All untrusted text is rendered with textContent, never innerHTML. */
"use strict";

import { request } from "./api.js";
import { byId, element } from "./dom.js";
import { closeEditor, editorPayload, openEditor, openEditorAt, showDetail } from "./editor.js";
import { addDays, formatRangeTitle, formatTime, monthMatrix, nextSaveStep, startOfDay, visibleRange } from "./model.js";
import { renderAgenda, renderMonth, renderWeek } from "./views.js";

const state = {
  view: "week",
  anchor: new Date(),
  query: "",
  events: [],
  total: 0,
  includeCancelled: false,
  agendaOffset: 0,
  editing: null,
  pendingMove: null,
  previousView: null,
  motion: "in",
};

function setStatus(message) {
  byId("status").textContent = message || "";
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
  button.addEventListener("click", () => openEvent(event));
  return button;
}

function openEvent(event) {
  showDetail(event, { onEdit: openEditorFor, onCancel: cancelFromDetail, onClose: () => {} });
}

function openEditorFor(event, defaults = {}) {
  // The pending reschedule confirmation belongs to the form being opened, not to the last one.
  state.pendingMove = null;
  state.editing = event;
  openEditor(event, defaults);
}

function createAt(day, minutes) {
  state.pendingMove = null;
  openEditorAt(day, minutes);
}

async function cancelFromDetail(event) {
  if (!window.confirm(`Cancel "${event.title}"? It stays in history.`)) return;
  try {
    await request(`api/v1/events/${event.id}`, { method: "DELETE" });
    setStatus("Event cancelled (kept in history).");
    await load();
    openEvent({ ...event, status: "cancelled" });
  } catch (error) {
    setStatus(error.message);
  }
}

function renderLoading() {
  byId("view").replaceChildren(element("p", { class: "empty", text: "Loading…" }));
}

function renderError(message) {
  const retry = element("button", { type: "button", class: "button button--quiet", text: "Try again" });
  retry.addEventListener("click", () => load());
  byId("view").replaceChildren(
    element("div", { class: "callout callout--error" }, [element("p", { text: message }), retry]),
  );
}

function renderEmpty() {
  const create = element("button", { type: "button", class: "button button--primary", text: "New event" });
  create.addEventListener("click", () => openEditorFor(null));
  byId("view").replaceChildren(
    element("div", { class: "empty" }, [element("p", { text: "Nothing here yet." }), create]),
  );
}

function renderList(container) {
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

function render() {
  const container = byId("view");
  byId("period-title").textContent = formatRangeTitle(state.view, state.anchor);
  container.dataset.motion = state.motion;
  state.motion = "in";
  const range = visibleRange(state.view, state.anchor);
  const now = new Date();
  const viewingToday = now.getTime() >= range.start.getTime() && now.getTime() < range.end.getTime();
  const todayButton = byId("today");
  todayButton.classList.toggle("is-current", viewingToday);
  if (viewingToday) todayButton.setAttribute("aria-current", "date");
  else todayButton.removeAttribute("aria-current");
  container.replaceChildren();
  if (state.view === "month") {
    renderMonth(container, {
      days: monthMatrix(state.anchor),
      events: state.events,
      today: new Date(),
      onOpenEvent: openEvent,
      onOpenDay: (day) => {
        state.motion = "next";
        state.anchor = day;
        setView("day");
      },
      onMore: (day) => {
        state.motion = "next";
        state.anchor = day;
        setView("day");
      },
    });
    return;
  }
  if (state.view === "week" || state.view === "day") {
    const { start } = visibleRange(state.view, state.anchor);
    const days = Array.from({ length: state.view === "week" ? 7 : 1 }, (_, index) =>
      addDays(start, index),
    );
    renderWeek(container, {
      days,
      events: state.events,
      now: new Date(),
      selected: state.anchor,
      onOpenEvent: openEvent,
      onCreateAt: createAt,
      onSelectDay: (day) => {
        state.motion = day.getTime() > state.anchor.getTime() ? "next" : "prev";
        state.anchor = day;
        render();
      },
    });
    return;
  }
  if (state.view === "agenda") {
    if (state.events.length === 0) {
      renderEmpty();
      return;
    }
    renderAgenda(container, {
      events: state.events,
      total: state.total,
      includeCancelled: state.includeCancelled,
      query: state.query,
      onOpenEvent: openEvent,
      onToggleCancelled: (checked) => {
        state.includeCancelled = checked;
        state.agendaOffset = 0;
        load();
      },
      onShowMore: () => {
        state.agendaOffset += 200;
        load({ append: true });
      },
      onClearSearch: clearSearch,
    });
    return;
  }
  if (state.events.length === 0) {
    renderEmpty();
    return;
  }
  renderList(container);
}

async function load({ append = false } = {}) {
  // A non-append load is a fresh list: its page offset starts over.
  if (!append) state.agendaOffset = 0;
  const params = new URLSearchParams({ limit: "200" });
  if (state.view === "agenda") params.set("offset", String(state.agendaOffset));
  if (state.view === "agenda" && state.query) {
    // A search is not bound to the visible range: it pages through every match.
    params.set("q", state.query);
  } else {
    const { start, end } = visibleRange(state.view, state.anchor);
    params.set("start", start.toISOString());
    params.set("end", end.toISOString());
  }
  if (state.view === "agenda" && state.includeCancelled) params.set("include_cancelled", "true");
  if (!append) renderLoading();
  try {
    const body = await request(`api/v1/events?${params}`);
    state.events = append ? [...state.events, ...body.items] : body.items;
    state.total = body.total;
    setStatus(`${body.total} event(s)`);
    render();
  } catch (error) {
    state.motion = "in";
    setStatus("");
    renderError(error.message);
  }
}

function setView(view) {
  state.view = view;
  state.agendaOffset = 0;
  for (const button of document.querySelectorAll("[data-view]")) {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  load();
}

function timeChanged(payload) {
  if (state.editing === null) return false;
  return (
    new Date(payload.start_at).getTime() !== new Date(state.editing.start_at).getTime() ||
    new Date(payload.end_at).getTime() !== new Date(state.editing.end_at).getTime()
  );
}

async function move(id, payload) {
  await request(`api/v1/events/${id}/reschedule`, {
    method: "POST",
    body: JSON.stringify({
      new_start_at: payload.start_at,
      new_end_at: payload.end_at,
      confirmed_consequences: true,
    }),
  });
}

async function save(event) {
  event.preventDefault();
  const payload = editorPayload();
  const id = byId("event-id").value;
  const changed = timeChanged(payload);
  let requiresConfirmation = false;
  byId("editor-status").textContent = "";
  try {
    let step = nextSaveStep({
      isNew: !id,
      pendingMove: state.pendingMove,
      timeChanged: changed,
      requiresConfirmation: false,
    });
    if (step === "preview") {
      const preview = await request(`api/v1/events/${id}/reschedule/preview`, {
        method: "POST",
        body: JSON.stringify({ new_start_at: payload.start_at, new_end_at: payload.end_at }),
      });
      requiresConfirmation = preview.requires_confirmation;
      step = nextSaveStep({
        isNew: false,
        pendingMove: state.pendingMove,
        timeChanged: changed,
        requiresConfirmation,
      });
      if (step === "preview") {
        state.pendingMove = true;
        byId("consequences").hidden = false;
        const list = byId("consequence-list");
        list.replaceChildren();
        for (const line of preview.consequences) list.append(element("li", { text: line }));
        for (const conflict of preview.conflicts) {
          list.append(element("li", { text: `Conflict: ${conflict.title}` }));
        }
        setStatus("Confirm the consequences before saving.");
        return;
      }
    }
    if (step === "create") {
      await request("api/v1/events", { method: "POST", body: JSON.stringify(payload) });
    } else {
      // The reschedule endpoint is the only write that moves an event.
      if (step === "confirm" || step === "move") await move(id, payload);
      const { start_at: _start, end_at: _end, ...fields } = payload;
      await request(`api/v1/events/${id}`, { method: "PATCH", body: JSON.stringify(fields) });
    }
    closeEditor(true);
    setStatus("Saved.");
    await load();
  } catch (error) {
    // Keep the editor open with the reason next to the form, not only in the page status.
    byId("editor-status").textContent = error.message;
  }
}

async function cancelEvent() {
  const id = byId("event-id").value;
  if (!id) return;
  if (!window.confirm(`Cancel "${byId("title").value}"? It stays in history.`)) return;
  try {
    await request(`api/v1/events/${id}`, { method: "DELETE" });
    closeEditor(true);
    setStatus("Event cancelled (kept in history).");
    await load();
  } catch (error) {
    // The editor stays open: the reason belongs next to the form.
    byId("editor-status").textContent = error.message;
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

function syncSearchClear() {
  byId("search-clear").hidden = !byId("search").value;
}

function clearSearch() {
  byId("search").value = "";
  state.query = "";
  syncSearchClear();
  const back = state.view === "agenda" ? state.previousView : null;
  state.previousView = null;
  state.motion = "in";
  if (back) setView(back);
  else load();
}

byId("search").addEventListener("input", syncSearchClear);
byId("search-clear").addEventListener("click", clearSearch);
byId("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  // Remember where the search started: Agenda is a detour, not a destination.
  if (state.view !== "agenda") state.previousView = state.view;
  state.query = byId("search").value.trim();
  state.motion = "in";
  // The agenda carries results across all dates; setView resets the page offset.
  setView("agenda");
});
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => {
    // Choosing a view ends the search instead of leaving an invisible filter behind.
    state.query = "";
    byId("search").value = "";
    syncSearchClear();
    state.previousView = null;
    state.motion = "in";
    setView(button.dataset.view);
  });
}
byId("previous").addEventListener("click", () => {
  state.motion = "prev";
  if (state.view === "month") {
    // A month is not 31 days: move to the first of the neighbouring month.
    state.anchor = new Date(state.anchor.getFullYear(), state.anchor.getMonth() - 1, 1);
  } else {
    state.anchor = addDays(state.anchor, state.view === "day" ? -1 : -7);
  }
  load();
});
byId("next").addEventListener("click", () => {
  state.motion = "next";
  if (state.view === "month") {
    state.anchor = new Date(state.anchor.getFullYear(), state.anchor.getMonth() + 1, 1);
  } else {
    state.anchor = addDays(state.anchor, state.view === "day" ? 1 : 7);
  }
  load();
});
byId("today").addEventListener("click", () => {
  state.motion = "in";
  state.anchor = new Date();
  load();
});
byId("new-event").addEventListener("click", () => openEditorFor(null));
byId("cancel-event").addEventListener("click", cancelEvent);
byId("event-form").addEventListener("submit", save);
for (const id of ["start_at", "end_at"]) {
  byId(id).addEventListener("input", () => {
    // A shown consequence belongs to the times it was previewed for.
    state.pendingMove = null;
    byId("consequences").hidden = true;
    byId("consequence-list").replaceChildren();
  });
}
byId("confirm-reschedule").addEventListener("click", () => byId("event-form").requestSubmit());
byId("import-form").addEventListener("submit", importFile);

// A browser-restored query fills #search before this script runs; sync its clear control.
syncSearchClear();
load();
