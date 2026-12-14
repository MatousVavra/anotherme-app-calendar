/* Pure calendar math: no DOM, no network. Times are local to the browser. */
"use strict";

export function startOfDay(value) {
  const day = new Date(value);
  day.setHours(0, 0, 0, 0);
  return day;
}

export function addDays(value, days) {
  // setDate on a copy is DST-safe: it keeps the local wall clock, not a fixed 24h.
  const copy = new Date(value);
  copy.setDate(copy.getDate() + days);
  return copy;
}

export function startOfWeek(value) {
  const day = startOfDay(value);
  return addDays(day, -((day.getDay() + 6) % 7));
}

export function monthMatrix(anchor) {
  const first = startOfWeek(new Date(anchor.getFullYear(), anchor.getMonth(), 1));
  return Array.from({ length: 42 }, (_, index) => addDays(first, index));
}

export function visibleRange(view, anchor) {
  const day = startOfDay(anchor);
  if (view === "month") {
    const start = monthMatrix(day)[0];
    return { start, end: addDays(start, 42) };
  }
  if (view === "week") {
    const start = startOfWeek(day);
    return { start, end: addDays(start, 7) };
  }
  if (view === "day") return { start: day, end: addDays(day, 1) };
  return { start: day, end: addDays(day, 30) };
}

function pad(value) {
  return String(value).padStart(2, "0");
}

export function formatClock(value) {
  const date = new Date(value);
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatTime(iso, allDay) {
  return allDay ? "All day" : formatClock(iso);
}

export function formatRangeTitle(view, anchor, locale = undefined) {
  const month = (date, style = "short") =>
    new Intl.DateTimeFormat(locale, { month: style }).format(date);
  const year = (date) => date.getFullYear();
  if (view === "month") {
    return `${month(anchor, "long")} ${year(anchor)}`;
  }
  if (view === "week") {
    const first = startOfWeek(anchor);
    const last = addDays(first, 6);
    if (first.getMonth() === last.getMonth()) {
      return `${first.getDate()} – ${last.getDate()} ${month(last)} ${year(last)}`;
    }
    return `${first.getDate()} ${month(first)} ${year(first)} – ${last.getDate()} ${month(last)} ${year(last)}`;
  }
  if (view === "day") {
    const weekday = new Intl.DateTimeFormat(locale, { weekday: "short" }).format(anchor);
    return `${weekday} ${anchor.getDate()} ${month(anchor)} ${year(anchor)}`;
  }
  return `${anchor.getDate()} ${month(anchor)} ${year(anchor)}`;
}
