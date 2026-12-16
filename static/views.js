/* DOM renderers for the calendar views. Layout math lives in model.js; this file only builds nodes.
   Every untrusted string is set with textContent, never innerHTML. */
"use strict";

import { element } from "./dom.js";
import { HOUR_HEIGHT, formatClock, groupByDay, layoutDay } from "./model.js";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function sameDay(a, b) {
  return a.toDateString() === b.toDateString();
}

function eventLabel(event) {
  const time = event.all_day ? "All day" : formatClock(event.start_at);
  const flag = event.importance >= 4 ? ` !${event.importance}` : "";
  const due = event.hard_deadline_at ? " · due" : "";
  return `${time} ${event.title}${flag}${due}`;
}

export function eventButton(event, onOpenEvent, className = "event-chip") {
  const classes = [className];
  if (event.all_day) classes.push("event-chip--allday");
  if (event.status === "cancelled") classes.push("event-chip--cancelled");
  const button = element("button", {
    type: "button",
    class: classes.join(" "),
    text: eventLabel(event),
    title: event.title,
  });
  button.addEventListener("click", () => onOpenEvent(event));
  return button;
}

export function renderMonth(container, { days, events, today, onOpenEvent, onOpenDay, onMore }) {
  const grouped = groupByDay(events);
  const anchorMonth = days[7] ? days[7].getMonth() : days[0].getMonth();

  const weekdays = element("div", { class: "month__weekdays" });
  for (const name of WEEKDAYS) weekdays.append(element("span", { text: name }));

  const grid = element("div", { class: "month__grid" });
  for (const day of days) {
    const classes = ["month-day"];
    if (day.getMonth() !== anchorMonth) classes.push("month-day--outside");
    if (sameDay(day, today)) classes.push("month-day--today");
    const cell = element("div", { class: classes.join(" ") });

    const dateLabel = day.toDateString();
    const number = element("button", {
      type: "button",
      class: "month-day__number",
      text: String(day.getDate()),
      "aria-label": `${day.getDate()} ${dateLabel.slice(4, 7)} ${day.getFullYear()}`,
    });
    number.addEventListener("click", () => onOpenDay(day));
    cell.append(number);

    const list = element("div", { class: "month-day__events" });
    const dayEvents = [...(grouped.get(dateLabel) ?? [])].sort(
      (a, b) => Number(b.all_day) - Number(a.all_day) || new Date(a.start_at) - new Date(b.start_at),
    );
    const shown = dayEvents.slice(0, 3);
    for (const event of shown) list.append(eventButton(event, onOpenEvent));
    if (dayEvents.length > shown.length) {
      const more = element("button", {
        type: "button",
        class: "month-day__more",
        text: `+${dayEvents.length - shown.length} more`,
      });
      more.addEventListener("click", () => onMore(day, dayEvents.length - shown.length));
      list.append(more);
    }
    cell.append(list);
    grid.append(cell);
  }
  container.replaceChildren(weekdays, grid);
}

function weekEventButton(event, onOpenEvent) {
  const classes = ["week-event"];
  if (event.all_day) classes.push("week-event--allday");
  if (event.status === "cancelled") classes.push("week-event--cancelled");
  const button = element("button", { type: "button", class: classes.join(" ") });
  button.append(
    element("b", { text: event.all_day ? "All day" : formatClock(event.start_at) }),
    element("span", { text: event.title }),
  );
  button.addEventListener("click", () => onOpenEvent(event));
  return button;
}

export function renderWeek(container, { days, events, now, selected, onOpenEvent, onCreateAt, onSelectDay }) {
  const week = element("section", { class: "week" });
  week.style.setProperty("--columns", String(days.length));

  const strip = element("div", { class: "week__daystrip", role: "group", "aria-label": "Pick a day" });
  for (const day of days) {
    const button = element("button", {
      type: "button",
      text: String(day.getDate()),
      "aria-pressed": String(sameDay(day, selected)),
      "aria-label": day.toDateString(),
    });
    button.addEventListener("click", () => onSelectDay(day));
    strip.append(button);
  }
  week.append(strip);

  const head = element("div", { class: "week__head" });
  head.append(element("div", { class: "week__head-gutter" }));
  for (const day of days) {
    const classes = ["week__head-cell"];
    if (sameDay(day, now)) classes.push("week__head-cell--today");
    if (sameDay(day, selected)) classes.push("week__head-cell--selected");
    const cell = element("div", { class: classes.join(" ") });
    cell.append(
      element("span", { text: new Intl.DateTimeFormat(undefined, { weekday: "short" }).format(day) }),
      element("b", { text: String(day.getDate()) }),
    );
    head.append(cell);
  }
  week.append(head);

  const grouped = groupByDay(events);
  const allday = element("div", { class: "week__allday" });
  allday.append(element("div", { class: "week__allday-label", text: "all-day" }));
  for (const day of days) {
    const cell = element("div", {
      class: "week__allday-cell" + (sameDay(day, selected) ? " week__allday-cell--selected" : ""),
    });
    for (const event of (grouped.get(day.toDateString()) ?? []).filter((item) => item.all_day)) {
      cell.append(eventButton(event, onOpenEvent));
    }
    allday.append(cell);
  }
  week.append(allday);

  const scroll = element("div", { class: "week__scroll" });
  const grid = element("div", { class: "week__grid" });
  const gutter = element("div", { class: "week__gutter" });
  for (let hour = 0; hour < 24; hour += 1) {
    gutter.append(element("div", { class: "week__hour", text: `${String(hour).padStart(2, "0")}:00` }));
  }
  grid.append(gutter);

  for (const day of days) {
    const column = element("div", {
      class: "week__day" + (sameDay(day, selected) ? " week__day--selected" : ""),
    });
    column.style.height = `${24 * HOUR_HEIGHT}px`;
    const slot = element("button", {
      type: "button",
      class: "week__slot",
      title: "Click to create an event",
      "aria-label": `Create an event on ${day.toDateString()}`,
    });
    slot.addEventListener("click", (click) => {
      const minutes = Math.floor(((click.offsetY / HOUR_HEIGHT) * 60) / 30) * 30;
      onCreateAt(day, minutes);
    });
    column.append(slot);
    for (const item of layoutDay(events, day)) {
      const button = weekEventButton(item.event, onOpenEvent);
      button.style.top = `${item.top}px`;
      button.style.height = `${item.height}px`;
      button.style.left = `${(item.column / item.columns) * 100}%`;
      button.style.width = `${(1 / item.columns) * 100}%`;
      column.append(button);
    }
    if (sameDay(day, now)) {
      const line = element("div", { class: "week__now" });
      line.style.top = `${((now.getHours() * 60 + now.getMinutes()) / 60) * HOUR_HEIGHT}px`;
      column.append(line);
    }
    grid.append(column);
  }
  scroll.append(grid);
  week.append(scroll);
  container.replaceChildren(week);
  scroll.scrollTop = 7 * HOUR_HEIGHT;
}

export function renderAgenda(container, { events, total, includeCancelled, query = "", onOpenEvent, onToggleCancelled, onShowMore, onClearSearch }) {
  if (query) {
    const banner = element("div", { class: "agenda__search" });
    const back = element("button", { type: "button", class: "button button--quiet", text: "Back" });
    back.addEventListener("click", onClearSearch);
    banner.append(
      element("span", { class: "agenda__search-query", text: `Search: ${query}` }),
      back,
    );
    container.append(banner);
  }
  const tools = element("div", { class: "agenda__tools" });
  const check = element("input", { type: "checkbox", id: "show-cancelled" });
  check.checked = includeCancelled;
  check.addEventListener("change", () => onToggleCancelled(check.checked));
  tools.append(check, element("label", { for: "show-cancelled", text: "Show cancelled" }));
  if (events.length < total) {
    const more = element("button", {
      type: "button",
      class: "button button--quiet",
      text: `Load more (${events.length} of ${total})`,
    });
    more.addEventListener("click", onShowMore);
    tools.append(more);
  }
  container.append(tools);

  for (const [day, dayEvents] of groupByDay(events)) {
    const section = element("section", { class: "agenda__day" });
    section.append(element("h2", { text: new Date(day).toDateString() }));
    for (const event of dayEvents) {
      const classes = ["agenda__row"];
      if (event.status === "cancelled") classes.push("agenda__row--cancelled");
      const row = element("button", { type: "button", class: classes.join(" ") });
      const meta = [
        event.importance >= 4 ? `!${event.importance}` : "",
        event.status !== "confirmed" ? event.status : "",
        event.location || "",
      ].filter(Boolean);
      row.append(
        element("span", { class: "agenda__time", text: event.all_day ? "All day" : formatClock(event.start_at) }),
        element("span", { class: "agenda__title", text: event.title }),
        element("span", { class: "agenda__meta", text: meta.join(" · ") }),
      );
      row.addEventListener("click", () => onOpenEvent(event));
      section.append(row);
    }
    container.append(section);
  }
}
