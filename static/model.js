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

export const HOUR_HEIGHT = 44
export const MIN_EVENT_HEIGHT = 20

export function clipToDay(event, dayStart) {
  if (event.all_day) return null
  const day = startOfDay(dayStart);
  const dayEnd = addDays(day, 1);
  const start = new Date(event.start_at).getTime();
  const end = new Date(event.end_at).getTime();
  const clippedStart = Math.max(start, day.getTime());
  const clippedEnd = Math.min(end, dayEnd.getTime());
  if (clippedEnd <= clippedStart) return null;
  // shortcut: a DST day is 23 or 25 hours but the grid is 24; minutes are clamped to it.
  return {
    start: Math.min((clippedStart - day.getTime()) / 60000, 1440),
    end: Math.min((clippedEnd - day.getTime()) / 60000, 1440),
  };
}

export function layoutDay(events, dayStart) {
  const clipped = events
    .map((event) => ({ event, span: clipToDay(event, dayStart) }))
    .filter((item) => item.span !== null)
    .sort((a, b) => a.span.start - b.span.start || b.span.end - a.span.end);
  const positioned = [];
  let cluster = [];
  let clusterEnd = -Infinity;
  const flush = () => {
    const columnEnds = [];
    const placed = cluster.map((item) => {
      let column = columnEnds.findIndex((end) => end <= item.span.start);
      if (column === -1) {
        column = columnEnds.length;
        columnEnds.push(item.span.end);
      } else {
        columnEnds[column] = item.span.end;
      }
      return { ...item, column };
    });
    for (const item of placed) {
      positioned.push({
        event: item.event,
        top: (item.span.start / 60) * HOUR_HEIGHT,
        height: Math.max(((item.span.end - item.span.start) / 60) * HOUR_HEIGHT, MIN_EVENT_HEIGHT),
        column: item.column,
        columns: columnEnds.length,
      });
    }
    cluster = [];
    clusterEnd = -Infinity;
  };
  for (const item of clipped) {
    if (cluster.length > 0 && item.span.start >= clusterEnd) flush();
    cluster.push(item);
    clusterEnd = Math.max(clusterEnd, item.span.end);
  }
  if (cluster.length > 0) flush();
  return positioned;
}

export function groupByDay(events) {
  const groups = new Map();
  for (const event of events) {
    const end = new Date(event.end_at);
    // An event belongs to every day it touches; the end instant is exclusive.
    for (let cursor = startOfDay(event.start_at); cursor < end; cursor = addDays(cursor, 1)) {
      const key = cursor.toDateString();
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(event);
    }
  }
  return groups;
}

export function nextSaveStep({ isNew, pendingMove, timeChanged, requiresConfirmation }) {
  // The one place that decides which write a Save performs. A move is never dropped, and it is
  // never sent before its consequences were shown and confirmed.
  if (isNew) return "create";
  if (pendingMove) return "confirm";
  if (timeChanged && requiresConfirmation) return "preview";
  if (timeChanged) return "move";
  return "patch";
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
