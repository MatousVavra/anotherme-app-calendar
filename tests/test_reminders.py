"""Reminder delivery: due reminders become idempotent Core notices."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from anotherme_app_sdk import AppDatabase

from calendar_app.db import load_migrations
from calendar_app.models import CalendarEvent
from calendar_app.reminders import ReminderWorker
from calendar_app.repository import CalendarRepository

pytestmark = pytest.mark.anyio


class FakeNotifier:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = False

    async def notify(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("core down")
        title = kwargs["title"]
        if not title.strip() or len(title) > 200 or len(kwargs["body"]) > 4000:
            raise RuntimeError("core rejected the notice")  # mirrors Core's notice limits
        self.calls.append(kwargs)
        return {"id": "n"}


@pytest.fixture
async def repository(tmp_path: Path) -> AsyncIterator[CalendarRepository]:
    database = AppDatabase(tmp_path / "calendar.db")
    await database.migrate(load_migrations())
    yield CalendarRepository(database)
    await database.close()


def calendar_event(**changes: Any) -> CalendarEvent:
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    fields: dict[str, Any] = {
        "title": "Dentist",
        "start_at": now + timedelta(minutes=10),
        "end_at": now + timedelta(minutes=40),
    }
    fields.update(changes)
    return CalendarEvent(id=uuid4(), created_at=now, updated_at=now, **fields)


async def add_event(repository: CalendarRepository, **changes: Any) -> CalendarEvent:
    event = calendar_event(**changes)
    await repository.insert(event)
    return event


async def test_due_reminder_is_sent_once_and_a_failure_is_retried(
    repository: CalendarRepository,
) -> None:
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    event = await add_event(repository, start_at=now + timedelta(minutes=10), reminders=[15])
    notifier = FakeNotifier()
    worker = ReminderWorker(repository, notifier, clock=lambda: now)

    assert await worker.tick() == 1
    assert notifier.calls == [
        {
            "title": event.title,
            "body": f"{event.title} starts at {event.start_at.isoformat()}",
            "kind": "info",
            "source_id": str(event.id),
            "idempotency_key": (
                f"calendar-reminder.{event.id.hex}.{int(event.start_at.timestamp())}.15"
            ),
        }
    ]
    key = notifier.calls[0]["idempotency_key"]
    assert re.fullmatch(r"[A-Za-z0-9._~-]+", key)  # Core's Idempotency-Key pattern
    assert len(key) <= 128  # Core's Idempotency-Key limit
    assert await worker.tick() == 0  # delivered once

    second = await add_event(repository, start_at=now + timedelta(minutes=5), reminders=[5])
    notifier.fail = True
    assert await worker.tick() == 0  # nothing marked on failure
    notifier.fail = False
    assert await worker.tick() == 1
    assert notifier.calls[-1]["source_id"] == str(second.id)


async def test_past_events_and_recurring_parents_are_not_reminded(
    repository: CalendarRepository,
) -> None:
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    await add_event(repository, start_at=now - timedelta(hours=1), reminders=[15])
    await add_event(
        repository, start_at=now + timedelta(minutes=30), reminders=[30], rrule="FREQ=DAILY"
    )
    await add_event(
        repository,
        start_at=now + timedelta(minutes=10),
        reminders=[10],
        status="cancelled",
    )
    # Inside the SQL window but due 13 minutes ago: past the grace window, so it must not fire.
    await add_event(repository, start_at=now - timedelta(minutes=3), reminders=[10])
    worker = ReminderWorker(repository, FakeNotifier(), clock=lambda: now)
    assert await worker.tick() == 0


async def test_over_long_and_blank_titles_are_bounded(
    repository: CalendarRepository,
) -> None:
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    event = await add_event(
        repository,
        title="Dentist " * 60,  # 480 characters; Calendar allows up to 500
        start_at=now + timedelta(minutes=10),
        reminders=[15],
    )
    blank = await add_event(
        repository, title="   ", start_at=now + timedelta(minutes=10), reminders=[15]
    )
    notifier = FakeNotifier()
    worker = ReminderWorker(repository, notifier, clock=lambda: now)

    assert await worker.tick() == 2
    calls = {call["source_id"]: call for call in notifier.calls}
    assert calls[str(event.id)]["title"] == event.title[:200]
    assert len(calls[str(event.id)]["title"]) == 200
    assert len(calls[str(event.id)]["body"]) <= 4000
    assert calls[str(blank.id)]["title"] == "Calendar reminder"


async def test_a_failing_tick_does_not_kill_the_loop(repository: CalendarRepository) -> None:
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    ticks = 0

    def clock() -> datetime:
        nonlocal ticks
        ticks += 1
        if ticks == 1:
            raise RuntimeError("transient failure")
        return now

    worker = ReminderWorker(repository, FakeNotifier(), clock=clock, interval_seconds=0)
    worker.start()
    for _ in range(50):
        await asyncio.sleep(0)
    await worker.stop()
    assert ticks >= 2
