"""Parameterized SQL access to the Calendar-owned SQLite file.

No domain rule lives here: the repository only maps rows to models and back.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from anotherme_app_sdk import AppDatabase

from .models import CalendarEvent

_COLUMNS = (
    "id",
    "title",
    "description",
    "location",
    "start_at",
    "end_at",
    "all_day",
    "timezone",
    "status",
    "reminders_json",
    "importance",
    "hard_deadline_at",
    "timing",
    "reschedulable",
    "scheduling_windows_json",
    "scheduling_notes",
    "rrule",
    "recurrence_parent_id",
    "recurrence_instance_start",
    "related_sources_json",
    "related_people_json",
    "extra_json",
    "created_at",
    "updated_at",
)
_JSON_COLUMNS = {
    "reminders",
    "scheduling_windows",
    "related_sources",
    "related_people",
    "extra_json",
}
_BOOL_COLUMNS = {"all_day", "reschedulable"}
_TIME_COLUMNS = {
    "start_at",
    "end_at",
    "hard_deadline_at",
    "recurrence_instance_start",
    "created_at",
    "updated_at",
}


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _field(column: str) -> str:
    """The model field behind a column; ``extra_json`` is a field name, not a suffix."""
    return "extra_json" if column == "extra_json" else column.removesuffix("_json")


def _to_row(event: CalendarEvent) -> dict[str, Any]:
    data = event.model_dump()
    row: dict[str, Any] = {}
    for column in _COLUMNS:
        field = _field(column)
        value = data[field]
        if field in _JSON_COLUMNS:
            row[column] = json.dumps(value, ensure_ascii=False)
        elif field in _BOOL_COLUMNS:
            row[column] = 1 if value else 0
        elif field in _TIME_COLUMNS:
            row[column] = _iso(value)
        elif isinstance(value, UUID):
            row[column] = str(value)
        else:
            row[column] = value
    return row


def _from_row(row: Any) -> CalendarEvent:
    data: dict[str, Any] = {}
    for column in _COLUMNS:
        field = _field(column)
        value = row[column]
        if field in _JSON_COLUMNS:
            data[field] = json.loads(value)
        elif field in _BOOL_COLUMNS:
            data[field] = bool(value)
        elif field in _TIME_COLUMNS:
            data[field] = None if value is None else datetime.fromisoformat(value)
        else:
            data[field] = value
    return CalendarEvent.model_validate(data)


class CalendarRepository:
    def __init__(self, db: AppDatabase) -> None:
        self.db = db

    async def insert(self, event: CalendarEvent) -> None:
        row = _to_row(event)
        columns = ", ".join(row)
        placeholders = ", ".join("?" for _ in row)
        await self.db.execute(
            f"INSERT INTO events ({columns}) VALUES ({placeholders})",
            tuple(row.values()),
        )

    async def update(self, event: CalendarEvent) -> None:
        row = _to_row(event)
        assignments = ", ".join(f"{column} = ?" for column in row if column != "id")
        values = tuple(value for column, value in row.items() if column != "id")
        await self.db.execute(
            f"UPDATE events SET {assignments} WHERE id = ?", (*values, str(event.id))
        )

    async def delete(self, event_id: UUID) -> None:
        await self.db.execute("DELETE FROM events WHERE id = ?", (str(event_id),))

    async def get(self, event_id: UUID) -> CalendarEvent | None:
        row = await self.db.fetch_one(
            "SELECT * FROM events WHERE id = ?", (str(event_id),)
        )
        return None if row is None else _from_row(row)

    async def list_all(self) -> list[CalendarEvent]:
        rows = await self.db.fetch_all(
            "SELECT * FROM events ORDER BY start_at, id"
        )
        return [_from_row(row) for row in rows]

    async def list_starting_before(self, instant: datetime) -> list[CalendarEvent]:
        rows = await self.db.fetch_all(
            "SELECT * FROM events WHERE start_at < ? ORDER BY start_at, id",
            (_iso(instant),),
        )
        return [_from_row(row) for row in rows]

    async def list_starting_between(
        self, start: datetime, end: datetime
    ) -> list[CalendarEvent]:
        rows = await self.db.fetch_all(
            "SELECT * FROM events WHERE start_at >= ? AND start_at <= ? "
            "ORDER BY start_at, id",
            (_iso(start), _iso(end)),
        )
        return [_from_row(row) for row in rows]

    # -- reminder deliveries -------------------------------------------------------------

    async def reminder_delivered(
        self, event_id: UUID, occurrence_start: str, minutes: int
    ) -> bool:
        row = await self.db.fetch_one(
            "SELECT 1 FROM reminder_deliveries "
            "WHERE event_id = ? AND occurrence_start = ? AND minutes = ?",
            (str(event_id), occurrence_start, minutes),
        )
        return row is not None

    async def mark_reminder_delivered(
        self, event_id: UUID, occurrence_start: str, minutes: int, now: datetime
    ) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO reminder_deliveries "
            "(event_id, occurrence_start, minutes, sent_at) VALUES (?, ?, ?, ?)",
            (str(event_id), occurrence_start, minutes, _iso(now)),
        )

    async def get_child(
        self, parent_id: UUID, original_start: datetime
    ) -> CalendarEvent | None:
        row = await self.db.fetch_one(
            "SELECT * FROM events WHERE recurrence_parent_id = ? "
            "AND recurrence_instance_start = ?",
            (str(parent_id), _iso(original_start)),
        )
        return None if row is None else _from_row(row)

    async def list_children(self, parent_id: UUID) -> list[CalendarEvent]:
        rows = await self.db.fetch_all(
            "SELECT * FROM events WHERE recurrence_parent_id = ? "
            "ORDER BY recurrence_instance_start, id",
            (str(parent_id),),
        )
        return [_from_row(row) for row in rows]

    # -- external projection links and app settings --------------------------------------

    async def upsert_link(
        self,
        *,
        event_id: UUID,
        provider: str,
        external_id: str,
        etag: str | None,
        snapshot_json: str,
        conflict_state: str | None,
        last_synced_at: datetime,
    ) -> None:
        await self.db.execute(
            "INSERT INTO external_links "
            "(event_id, provider, external_id, etag, last_synced_at, remote_snapshot_json, conflict_state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(provider, external_id) DO UPDATE SET "
            "event_id = excluded.event_id, etag = excluded.etag, "
            "last_synced_at = excluded.last_synced_at, "
            "remote_snapshot_json = excluded.remote_snapshot_json, "
            "conflict_state = excluded.conflict_state",
            (
                str(event_id),
                provider,
                external_id,
                etag,
                _iso(last_synced_at),
                snapshot_json,
                conflict_state,
            ),
        )

    async def get_link(self, provider: str, external_id: str) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            "SELECT * FROM external_links WHERE provider = ? AND external_id = ?",
            (provider, external_id),
        )
        return None if row is None else dict(row)

    async def get_link_for_event(
        self, provider: str, event_id: UUID
    ) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            "SELECT * FROM external_links WHERE provider = ? AND event_id = ?",
            (provider, str(event_id)),
        )
        return None if row is None else dict(row)

    async def update_link_state(
        self,
        *,
        provider: str,
        external_id: str,
        etag: str | None,
        snapshot_json: str,
        conflict_state: str | None,
        last_synced_at: datetime,
    ) -> None:
        await self.db.execute(
            "UPDATE external_links SET etag = ?, remote_snapshot_json = ?, "
            "conflict_state = ?, last_synced_at = ? "
            "WHERE provider = ? AND external_id = ?",
            (
                etag,
                snapshot_json,
                conflict_state,
                _iso(last_synced_at),
                provider,
                external_id,
            ),
        )

    async def delete_link(self, provider: str, external_id: str) -> None:
        await self.db.execute(
            "DELETE FROM external_links WHERE provider = ? AND external_id = ?",
            (provider, external_id),
        )

    async def list_conflicts(self, provider: str) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT * FROM external_links WHERE provider = ? "
            "AND conflict_state IS NOT NULL ORDER BY external_id",
            (provider,),
        )
        return [dict(row) for row in rows]

    async def count_links(self, provider: str) -> int:
        row = await self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM external_links WHERE provider = ?", (provider,)
        )
        return int(row["n"]) if row is not None else 0

    async def count_conflicts(self, provider: str) -> int:
        row = await self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM external_links "
            "WHERE provider = ? AND conflict_state IS NOT NULL",
            (provider,),
        )
        return int(row["n"]) if row is not None else 0

    async def get_setting(self, key: str) -> str | None:
        row = await self.db.fetch_one("SELECT value FROM settings WHERE key = ?", (key,))
        return None if row is None else str(row["value"])

    async def set_setting(self, key: str, value: str, now: datetime) -> None:
        await self.db.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value, _iso(now)),
        )

