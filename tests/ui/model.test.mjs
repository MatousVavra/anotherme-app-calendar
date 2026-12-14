import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  addDays,
  formatClock,
  formatRangeTitle,
  formatTime,
  monthMatrix,
  startOfDay,
  startOfWeek,
  visibleRange,
} from '../../static/model.js'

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
