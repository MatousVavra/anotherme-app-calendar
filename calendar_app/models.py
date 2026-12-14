"""Calendar domain types and their validation.

Times are stored as UTC instants (RFC 3339); the event's IANA ``timezone`` is retained because a
recurrence rule is expanded in local wall-clock time, so a weekly 09:00 meeting stays 09:00 across a
DST change. Unknown fields are preserved verbatim in ``extra_json`` instead of being discarded.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EventStatus = Literal["confirmed", "tentative", "cancelled"]
Timing = Literal["fixed", "limited", "flexible"]

MAX_REMINDER_MINUTES = 40320
MAX_RRULE_LENGTH = 1024


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include a timezone offset")
    return value


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


class RelatedSource(BaseModel):
    """Provenance link to the app record an event or note came from."""

    model_config = ConfigDict(extra="forbid")

    app_id: str = Field(min_length=1, max_length=253)
    record_id: str = Field(min_length=1, max_length=512)
    url: str | None = Field(default=None, max_length=2048)
    label: str | None = Field(default=None, max_length=200)


class RelatedPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    contact_id: str | None = Field(default=None, max_length=64)


class SchedulingWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_at: datetime
    end_at: datetime

    @field_validator("start_at", "end_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _require_aware(value)

    @model_validator(mode="after")
    def _ordered(self) -> "SchedulingWindow":
        if self.end_at <= self.start_at:
            raise ValueError("scheduling window end_at must be after start_at")
        return self


class EventFields(BaseModel):
    """Everything a person can set on an event; shared by create, update and output."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=100_000)
    location: str = Field(default="", max_length=1000)
    start_at: datetime
    end_at: datetime
    all_day: bool = False
    timezone: str = "UTC"
    status: EventStatus = "confirmed"
    reminders: list[int] = Field(default_factory=list)
    importance: int = Field(default=3, ge=1, le=5)
    hard_deadline_at: datetime | None = None
    timing: Timing = "fixed"
    reschedulable: bool = True
    scheduling_windows: list[SchedulingWindow] = Field(default_factory=list)
    scheduling_notes: str = Field(default="", max_length=10_000)
    rrule: str | None = None
    related_sources: list[RelatedSource] = Field(default_factory=list)
    related_people: list[RelatedPerson] = Field(default_factory=list)
    extra_json: dict[str, Any] = Field(default_factory=dict)

    @field_validator("start_at", "end_at", "hard_deadline_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value)

    @field_validator("timezone")
    @classmethod
    def _iana_timezone(cls, value: str) -> str:
        text = value.strip()
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("timezone must be an IANA timezone name") from None
        return text

    @field_validator("reminders")
    @classmethod
    def _reminder_bounds(cls, value: list[int]) -> list[int]:
        for minutes in value:
            if minutes < 0 or minutes > MAX_REMINDER_MINUTES:
                raise ValueError(
                    f"each reminder must be between 0 and {MAX_REMINDER_MINUTES} minutes"
                )
        return value

    @field_validator("rrule")
    @classmethod
    def _valid_rrule(cls, value: str | None, info: Any) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if text.upper().startswith("RRULE:"):
            text = text[6:].strip()
        if not text or len(text) > MAX_RRULE_LENGTH or any(
            character in text for character in "\r\n"
        ):
            raise ValueError("rrule is invalid")
        start = info.data.get("start_at")
        timezone = info.data.get("timezone") or "UTC"
        anchor = (
            start.astimezone(ZoneInfo(timezone))
            if isinstance(start, datetime)
            else datetime(2026, 1, 1)
        )
        try:
            rrulestr(f"RRULE:{text}", dtstart=anchor)
        except (ValueError, TypeError):
            raise ValueError("rrule is invalid") from None
        return text

    @field_validator("extra_json")
    @classmethod
    def _plain_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not all(isinstance(key, str) for key in value):
            raise ValueError("extra_json keys must be strings")
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            raise ValueError("extra_json must be plain JSON") from None
        return value

    @model_validator(mode="after")
    def _normalize_and_check(self) -> "EventFields":
        self.start_at = _utc(self.start_at)
        self.end_at = _utc(self.end_at)
        if self.hard_deadline_at is not None:
            self.hard_deadline_at = _utc(self.hard_deadline_at)
        for window in self.scheduling_windows:
            window.start_at = _utc(window.start_at)
            window.end_at = _utc(window.end_at)
        if self.all_day:
            zone = ZoneInfo(self.timezone)
            if self.end_at.astimezone(zone).date() < self.start_at.astimezone(zone).date():
                raise ValueError("all-day end date must not be before its start date")
        elif self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        if self.timing == "limited" and not self.scheduling_windows:
            raise ValueError("limited timing requires at least one scheduling window")
        return self


class EventCreate(EventFields):
    pass


class EventUpdate(BaseModel):
    """A partial patch; only fields actually present are applied."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    description: str | None = None
    location: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    all_day: bool | None = None
    timezone: str | None = None
    status: EventStatus | None = None
    reminders: list[int] | None = None
    importance: int | None = None
    hard_deadline_at: datetime | None = None
    timing: Timing | None = None
    reschedulable: bool | None = None
    scheduling_windows: list[SchedulingWindow] | None = None
    scheduling_notes: str | None = None
    rrule: str | None = None
    related_sources: list[RelatedSource] | None = None
    related_people: list[RelatedPerson] | None = None
    extra_json: dict[str, Any] | None = None


class CalendarEvent(EventFields):
    """A stored event row: a single event, a recurrence master, or an exception."""

    id: UUID
    recurrence_parent_id: UUID | None = None
    recurrence_instance_start: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("recurrence_instance_start")
    @classmethod
    def _aware_instance(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value).astimezone(UTC)


class EventOccurrence(CalendarEvent):
    """An expanded instance. ``occurrence_start`` is the original instance start it belongs to."""

    occurrence_start: datetime | None = None


class ExceptionCreate(BaseModel):
    """Cancel or override one instance of a recurring event."""

    model_config = ConfigDict(extra="forbid")

    original_start: datetime
    action: Literal["cancel", "override"]
    override: EventUpdate | None = None

    @field_validator("original_start")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _require_aware(value).astimezone(UTC)

    @model_validator(mode="after")
    def _override_matches_action(self) -> "ExceptionCreate":
        if self.action == "override" and self.override is None:
            raise ValueError("override action requires override fields")
        return self


class RescheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_start_at: datetime
    new_end_at: datetime | None = None
    confirmed_consequences: bool = False

    @field_validator("new_start_at", "new_end_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value)
