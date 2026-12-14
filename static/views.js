/* DOM renderers for the calendar views. Layout math lives in model.js; this file only builds nodes.
   Every untrusted string is set with textContent, never innerHTML. */
"use strict";

import { formatClock, groupByDay } from "./model.js";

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
