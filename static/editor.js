/* The event detail panel and the editor form. Every untrusted string is text, never markup. */
"use strict";

import { byId, element } from "./dom.js";
import { formatTime } from "./model.js";

function localInputValue(value) {
  if (!value) return "";
  const date = new Date(value);
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

function isoFromInput(value) {
  return value ? new Date(value).toISOString() : "";
}

// The form as it was filled: closing an untouched editor is not a "discard".
let baseline = null;

function isDirty() {
  return baseline !== null && JSON.stringify(editorPayload()) !== baseline;
}

function toggleAllDay() {
  const allDay = byId("all_day").checked;
  // Disabled inputs keep their values (switching back is lossless) but stop being
  // required datetime values that the browser would refuse to submit.
  for (const id of ["start_at", "end_at"]) byId(id).disabled = allDay;
}

function windowRow(start = "", end = "") {
  const startInput = element("input", { type: "datetime-local", "aria-label": "Window start" });
  startInput.value = start;
  const endInput = element("input", { type: "datetime-local", "aria-label": "Window end" });
  endInput.value = end;
  const remove = element("button", { type: "button", class: "button button--quiet", text: "Remove" });
  const item = element("li", {}, [startInput, endInput, remove]);
  remove.addEventListener("click", () => item.remove());
  return item;
}

function toggleWindows() {
  byId("scheduling-windows").hidden = byId("timing").value !== "limited";
}

export function fillEditor(event, defaults = {}) {
  const start = event ? event.start_at : defaults.start ?? new Date().toISOString();
  const end = event
    ? event.end_at
    : defaults.end ?? new Date(Date.now() + 3600000).toISOString();
  const fields = {
    "event-id": event ? event.id : "",
    title: event ? event.title : "",
    description: event ? event.description : "",
    location: event ? event.location : "",
    start_at: localInputValue(start),
    end_at: localInputValue(end),
    timezone: event ? event.timezone : Intl.DateTimeFormat().resolvedOptions().timeZone,
    "event-status": event ? event.status : "confirmed",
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
  toggleAllDay();
  byId("cancel-event").hidden = !event;
  for (const details of byId("editor").querySelectorAll("details")) details.open = false;
  byId("consequences").hidden = true;
  byId("consequence-list").replaceChildren();
  byId("editor-status").textContent = "";
  byId("window-list").replaceChildren();
  for (const window of event?.scheduling_windows ?? []) {
    byId("window-list").append(
      windowRow(localInputValue(window.start_at), localInputValue(window.end_at)),
    );
  }
  toggleWindows();
  baseline = JSON.stringify(editorPayload());
}

export function openEditor(event, defaults = {}) {
  fillEditor(event, defaults);
  byId("editor-title").textContent = event ? "Edit event" : "New event";
  byId("editor").showModal();
}

export function openEditorAt(day, minutes) {
  const start = new Date(day);
  start.setHours(0, minutes, 0, 0);
  openEditor(null, { start: start.toISOString(), end: new Date(start.getTime() + 60000 * 60).toISOString() });
}

export function closeEditor(force = false) {
  if (!force && isDirty() && !window.confirm("Discard unsaved changes?")) return;
  baseline = null;
  byId("editor").close();
}

export function editorPayload() {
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
    ? [{ name: byId("person_name").value, contact_id: byId("person_contact").value || null }]
    : [];
  const windows = [...byId("window-list").querySelectorAll("li")]
    .map((item) => {
      const [start, end] = item.querySelectorAll("input");
      return { start_at: isoFromInput(start.value), end_at: isoFromInput(end.value) };
    })
    .filter((window) => window.start_at && window.end_at);
  return {
    title: byId("title").value,
    description: byId("description").value,
    location: byId("location").value,
    start_at: isoFromInput(byId("start_at").value),
    end_at: isoFromInput(byId("end_at").value),
    all_day: byId("all_day").checked,
    timezone: byId("timezone").value || "UTC",
    status: byId("event-status").value,
    reminders,
    importance: Number(byId("importance").value || 3),
    hard_deadline_at: byId("hard_deadline_at").value
      ? isoFromInput(byId("hard_deadline_at").value)
      : null,
    timing: byId("timing").value,
    scheduling_windows: windows,
    reschedulable: byId("reschedulable").checked,
    scheduling_notes: byId("scheduling_notes").value,
    rrule: byId("rrule").value || null,
    related_sources: sources,
    related_people: people,
  };
}

function definition(term, value) {
  return [element("dt", { text: term }), element("dd", { text: value })];
}

function when(event) {
  const day = new Date(event.start_at).toDateString();
  if (event.all_day) return `${day} · all day`;
  return `${day} · ${formatTime(event.start_at, false)} – ${formatTime(event.end_at, false)}`;
}

export function showDetail(event, { onEdit, onCancel, onClose }) {
  const panel = byId("detail");
  const dl = element("dl");
  dl.append(...definition("When", `${when(event)} (${event.timezone})`));
  if (event.location) dl.append(...definition("Location", event.location));
  if (event.description) dl.append(...definition("Description", event.description));
  dl.append(...definition("Importance", String(event.importance)));
  dl.append(...definition("Timing", event.timing));
  if (event.scheduling_windows?.length) {
    dl.append(
      ...definition(
        "Windows",
        event.scheduling_windows
          .map((window) => `${new Date(window.start_at).toLocaleString()} – ${new Date(window.end_at).toLocaleString()}`)
          .join("; "),
      ),
    );
  }
  if (event.hard_deadline_at) {
    dl.append(...definition("Deadline", new Date(event.hard_deadline_at).toLocaleString()));
  }
  if (event.reminders?.length) dl.append(...definition("Reminders", `${event.reminders.join(", ")} min before`));
  if (event.rrule) dl.append(...definition("Repeats", event.rrule));
  for (const source of event.related_sources ?? []) {
    dl.append(...definition("Source", `${source.app_id} · ${source.record_id}${source.label ? ` (${source.label})` : ""}`));
  }
  for (const person of event.related_people ?? []) dl.append(...definition("Person", person.name));
  dl.append(...definition("Status", event.status));

  const edit = element("button", { type: "button", class: "button button--primary", text: "Edit" });
  edit.addEventListener("click", () => onEdit(event));
  const close = element("button", { type: "button", class: "button button--quiet", text: "Close" });
  close.addEventListener("click", () => {
    panel.hidden = true;
    onClose();
  });
  const actions = element("div", { class: "actions" }, [edit]);
  if (event.status !== "cancelled") {
    const cancel = element("button", { type: "button", class: "button button--danger", text: "Cancel event" });
    cancel.addEventListener("click", () => onCancel(event));
    actions.append(cancel);
  }
  actions.append(close);
  panel.replaceChildren(element("h2", { id: "detail-title", text: event.title }), dl, actions);
  panel.hidden = false;
  // The panel may sit below the fold (a phone month grid is tall): bring it into view.
  panel.tabIndex = -1;
  panel.focus({ preventScroll: true });
  panel.scrollIntoView({ block: "nearest" });
}

// The editor's own controls. Module scripts run after parsing, so the shell exists here.
byId("add-window").addEventListener("click", () => byId("window-list").append(windowRow()));
byId("timing").addEventListener("change", toggleWindows);
byId("all_day").addEventListener("change", toggleAllDay);
byId("close-editor").addEventListener("click", () => closeEditor());
byId("editor").addEventListener("cancel", (event) => {
  // Escape would close the dialog and silently drop edits; ask first.
  event.preventDefault();
  closeEditor();
});
