import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  HOUR_HEIGHT,
  MIN_EVENT_HEIGHT,
  addDays,
  clipToDay,
  formatClock,
  formatRangeTitle,
  formatTime,
  groupByDay,
  layoutDay,
  monthMatrix,
  nextSaveStep,
  startOfDay,
  startOfWeek,
  visibleRange,
} from '../../static/model.js'

const event = (id, start, end, allDay = false) => ({
  id, start_at: start, end_at: end, all_day: allDay, title: id, status: 'confirmed', importance: 3,
})

test('a week starts on Monday', () => {
  assert.equal(startOfWeek(new Date(2026, 11, 13)).toDateString(), new Date(2026, 11, 7).toDateString())
  assert.equal(startOfWeek(new Date(2026, 11, 14)).toDateString(), new Date(2026, 11, 14).toDateString())
})

test('a month matrix is six Monday-first consecutive weeks around the month', () => {
  const cells = monthMatrix(new Date(2026, 11, 14))
  assert.equal(cells.length, 42)
  assert.equal(cells[0].toDateString(), new Date(2026, 10, 30).toDateString())
  assert.equal(cells[41].toDateString(), new Date(2027, 0, 10).toDateString())
  assert.equal(cells[0].getDay(), 1)
  assert.ok(cells.some((cell) => cell.getMonth() === 11 && cell.getDate() === 31))
  for (let index = 1; index < cells.length; index += 1) {
    assert.equal(cells[index].getTime(), addDays(cells[index - 1], 1).getTime())
  }
})

test('each view has one visible range', () => {
  const anchor = new Date(2026, 11, 14)
  assert.deepEqual(visibleRange('month', anchor), { start: new Date(2026, 10, 30), end: new Date(2027, 0, 11) })
  assert.deepEqual(visibleRange('week', anchor), { start: new Date(2026, 11, 14), end: new Date(2026, 11, 21) })
  assert.deepEqual(visibleRange('day', anchor), { start: new Date(2026, 11, 14), end: new Date(2026, 11, 15) })
  assert.deepEqual(visibleRange('agenda', anchor), { start: new Date(2026, 11, 14), end: new Date(2027, 0, 13) })
})

test('clock and event times are deterministic 24h text', () => {
  assert.equal(formatClock(new Date(2026, 11, 14, 9, 5)), '09:05')
  assert.equal(formatClock(new Date(2026, 11, 14, 23, 59)), '23:59')
  assert.equal(formatTime('2026-12-14T09:05:00', true), 'All day')
  assert.equal(formatTime('2026-12-14T09:05:00', false), '09:05')
})

test('range titles name the period', () => {
  assert.equal(formatRangeTitle('month', new Date(2026, 11, 14), 'en-US'), 'December 2026')
  assert.equal(formatRangeTitle('week', new Date(2026, 11, 14), 'en-US'), '14 – 20 Dec 2026')
  assert.equal(formatRangeTitle('week', new Date(2026, 11, 30), 'en-US'), '28 Dec 2026 – 3 Jan 2027')
  assert.equal(formatRangeTitle('day', new Date(2026, 11, 14), 'en-US'), 'Mon 14 Dec 2026')
})

test('an event is clipped to each day it touches', () => {
  const day = new Date(2026, 11, 14)
  const midnight = event('night', '2026-12-14T23:00:00', '2026-12-15T01:00:00')
  assert.deepEqual(clipToDay(midnight, day), { start: 23 * 60, end: 24 * 60 })
  assert.deepEqual(clipToDay(midnight, addDays(day, 1)), { start: 0, end: 60 })
  assert.equal(clipToDay(midnight, addDays(day, 2)), null)
})

test('overlapping events share columns per cluster, non-overlapping ones do not', () => {
  const day = new Date(2026, 11, 14)
  const events = [
    event('a', '2026-12-14T09:00:00', '2026-12-14T11:00:00'),
    event('b', '2026-12-14T09:30:00', '2026-12-14T10:00:00'),
    event('c', '2026-12-14T10:00:00', '2026-12-14T12:00:00'),
    event('d', '2026-12-14T14:00:00', '2026-12-14T15:00:00'),
  ]
  const placed = layoutDay(events, day)
  const byId = Object.fromEntries(placed.map((item) => [item.event.id, item]))
  assert.equal(byId.a.columns, 2)
  assert.equal(byId.b.columns, 2)
  assert.equal(byId.c.columns, 2)
  assert.equal(byId.d.columns, 1)
  assert.notEqual(byId.a.column, byId.b.column)
  assert.equal(byId.a.top, 9 * HOUR_HEIGHT)
  assert.equal(byId.a.height, 2 * HOUR_HEIGHT)
})

test('a short event keeps a readable minimum height', () => {
  const day = new Date(2026, 11, 14)
  const [placed] = layoutDay([event('tiny', '2026-12-14T09:00:00', '2026-12-14T09:05:00')], day)
  assert.equal(placed.height, MIN_EVENT_HEIGHT)
})

test('events are grouped by every day they touch', () => {
  const groups = groupByDay([
    event('one', '2026-12-14T09:00:00', '2026-12-14T10:00:00'),
    event('long', '2026-12-14T23:00:00', '2026-12-15T01:00:00'),
  ])
  assert.equal(groups.get(new Date(2026, 11, 14).toDateString()).length, 2)
  assert.equal(groups.get(new Date(2026, 11, 15).toDateString()).length, 1)
})

test('the save step never moves an event before consent and never drops a move', () => {
  const step = (changes) =>
    nextSaveStep({ isNew: false, pendingMove: false, timeChanged: false, requiresConfirmation: false, ...changes })
  assert.equal(step({ isNew: true }), 'create')
  assert.equal(step({ pendingMove: true }), 'confirm')
  assert.equal(step({ timeChanged: true, requiresConfirmation: true }), 'preview')
  assert.equal(step({ timeChanged: true }), 'move')
  assert.equal(step({}), 'patch')
})
