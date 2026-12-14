"""One loop that turns due Calendar reminders into idempotent Core notices.

Only non-recurring events are reminded; a delivery is recorded after Core accepted the notice, so a
failed call stays unmarked and is retried with the same idempotency key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from .models import MAX_REMINDER_MINUTES
from .repository import CalendarRepository

# Core rejects notices longer than these (core/app/tables/notifications.py); an over-long title or
# body would keep the delivery unmarked and retry until the grace window closes.
MAX_NOTIFICATION_TITLE = 200
MAX_NOTIFICATION_BODY = 4000


def utcnow() -> datetime:
    return datetime.now(UTC)


class ReminderWorker:
    """One loop that turns due Calendar reminders into idempotent Core notices."""

    def __init__(
        self,
        repository: CalendarRepository,
        notifier: Any,
        *,
        clock: Callable[[], datetime] = utcnow,
        interval_seconds: float = 30,
        grace_minutes: int = 5,
    ) -> None:
        self.repository = repository
        self.notifier = notifier
        self.clock = clock
        self.interval_seconds = interval_seconds
        self.grace_minutes = grace_minutes
        self._task: asyncio.Task[None] | None = None

    async def tick(self) -> int:
        now = self.clock()
        horizon = now + timedelta(minutes=MAX_REMINDER_MINUTES)
        sent = 0
        for event in await self.repository.list_starting_between(
            now - timedelta(minutes=self.grace_minutes), horizon
        ):
            if event.rrule is not None:
                # shortcut: recurring instances are not reminded, expand occurrences when needed
                continue
            if event.status != "confirmed":
                continue
            for minutes in sorted(set(event.reminders)):
                due = event.start_at - timedelta(minutes=minutes)
                if not (due <= now <= due + timedelta(minutes=self.grace_minutes)):
                    continue
                if await self.repository.reminder_delivered(
                    event.id, event.start_at.isoformat(), minutes
                ):
                    continue
                try:
                    # Core's Idempotency-Key allows only [A-Za-z0-9._~-], at most 128 characters.
                    await self.notifier.notify(
                        title=(event.title.strip() or "Calendar reminder")[
                            :MAX_NOTIFICATION_TITLE
                        ],
                        body=(f"{event.title} starts at {event.start_at.isoformat()}")[
                            :MAX_NOTIFICATION_BODY
                        ],
                        kind="info",
                        source_id=str(event.id),
                        idempotency_key=(
                            f"calendar-reminder.{event.id.hex}."
                            f"{int(event.start_at.timestamp())}.{minutes}"
                        ),
                    )
                except Exception:
                    continue  # Core is down: the delivery stays unmarked and the key is reused
                await self.repository.mark_reminder_delivered(
                    event.id, event.start_at.isoformat(), minutes, now
                )
                sent += 1
        return sent

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                pass  # one bad tick never kills the loop
            await asyncio.sleep(self.interval_seconds)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
