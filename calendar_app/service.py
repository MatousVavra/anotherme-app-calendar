"""Calendar domain rules.

Recurrence: one master row holds the RRULE and exception rows are keyed by the original instance
start; occurrences are expanded on read inside a bounded window and never materialized. Every
mutation that could move a commitment reports its consequences instead of silently moving it.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Callable
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from pydantic import ValidationError

from .models import (
    CalendarEvent,
    EventCreate,
    EventOccurrence,
    EventUpdate,
    ExceptionCreate,
    RescheduleRequest,
)
from .repository import CalendarRepository

MAX_EXPANSION_DAYS = 370
MAX_OCCURRENCES = 1000
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_PAGE = 200

_KNOWN_FIELDS = set(CalendarEvent.model_fields)


class CalendarError(Exception):
    """A domain failure with an HTTP status and a safe, structured detail."""

    def __init__(
        self, status_code: int, code: str, message: str, **extra: Any
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _overlaps(start: datetime, end: datetime, other_start: datetime, other_end: datetime) -> bool:
    return start < other_end and end > other_start


def _occurrence(event: CalendarEvent, original_start: datetime | None) -> EventOccurrence:
    return EventOccurrence(
        **event.model_dump(), occurrence_start=original_start
    )


def _safe_validation(error: ValidationError, status_code: int = 422) -> CalendarError:
    """Never quote the submitted value back; only the location and error kind."""
    errors = [
        {"loc": list(item["loc"]), "type": item["type"]}
        for item in error.errors(include_url=False, include_input=False)
    ]
    return CalendarError(
        status_code, "INVALID", "The submitted event is invalid", errors=errors
    )


class CalendarService:
    def __init__(
        self,
        repository: CalendarRepository,
        *,
        allow_hard_delete: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.allow_hard_delete = allow_hard_delete
        self.clock = clock or (lambda: datetime.now(UTC))

    # -- reading -------------------------------------------------------------------------

    async def get(self, event_id: UUID) -> CalendarEvent:
        event = await self.repository.get(event_id)
        if event is None:
            raise CalendarError(404, "NOT_FOUND", "Event not found")
        return event

    async def list_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        q: str | None = None,
        status: str | None = None,
        include_cancelled: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        if (start is None) != (end is None):
            raise CalendarError(422, "INVALID_RANGE", "start and end must be given together")
        if start is not None and end is not None:
            start, end = _utc(start), _utc(end)
            if end <= start:
                raise CalendarError(422, "INVALID_RANGE", "end must be after start")
            if end - start > timedelta(days=MAX_EXPANSION_DAYS):
                raise CalendarError(
                    422,
                    "WINDOW_TOO_LARGE",
                    f"the requested window exceeds {MAX_EXPANSION_DAYS} days",
                )
            candidates = await self.repository.list_starting_before(end)
            occurrences = await self._occurrences(candidates, start, end)
        else:
            occurrences = [
                _occurrence(event, event.recurrence_instance_start)
                for event in await self.repository.list_all()
            ]

        filtered = [item for item in occurrences if _matches(item, q, status, include_cancelled)]
        filtered.sort(key=lambda item: (item.start_at, str(item.id)))
        return {
            "items": filtered[offset : offset + limit],
            "total": len(filtered),
            "limit": limit,
            "offset": offset,
        }

    async def get_occurrence(
        self, event_id: UUID, occurrence_start: datetime | None
    ) -> EventOccurrence:
        event = await self.get(event_id)
        if occurrence_start is None:
            return _occurrence(event, event.recurrence_instance_start)
        instant = _utc(occurrence_start)
        if event.recurrence_parent_id is not None:
            if event.recurrence_instance_start == instant:
                return _occurrence(event, instant)
            raise CalendarError(404, "NOT_FOUND", "Occurrence not found")
        if event.rrule:
            duration = event.end_at - event.start_at
            for item in await self._expand_master(
                event, instant - duration, instant + duration + timedelta(seconds=1)
            ):
                if item.occurrence_start == instant:
                    return item
            raise CalendarError(404, "NOT_FOUND", "Occurrence not found")
        if event.start_at == instant:
            return _occurrence(event, instant)
        raise CalendarError(404, "NOT_FOUND", "Occurrence not found")

    async def list_exceptions(self, parent_id: UUID) -> dict[str, Any]:
        parent = await self.get(parent_id)
        children = await self.repository.list_children(parent.id)
        return {"items": children, "total": len(children)}

    async def find_conflicts(
        self,
        start: datetime,
        end: datetime,
        *,
        exclude_ids: set[UUID] | None = None,
    ) -> list[EventOccurrence]:
        excluded = exclude_ids or set()
        candidates = await self.repository.list_starting_before(end)
        occurrences = await self._occurrences(candidates, start, end)
        return [
            item
            for item in occurrences
            if item.status != "cancelled"
            and item.id not in excluded
            and _overlaps(item.start_at, item.end_at, start, end)
        ]

    async def availability(
        self, start: datetime, end: datetime, duration_minutes: int
    ) -> dict[str, Any]:
        start, end = _utc(start), _utc(end)
        if end <= start:
            raise CalendarError(422, "INVALID_RANGE", "end must be after start")
        if duration_minutes <= 0:
            raise CalendarError(422, "INVALID_DURATION", "duration_minutes must be positive")
        busy = sorted(
            (max(start, item.start_at), min(end, item.end_at))
            for item in await self.find_conflicts(start, end)
        )
        free: list[tuple[datetime, datetime]] = []
        cursor = start
        for busy_start, busy_end in busy:
            if busy_start > cursor:
                free.append((cursor, busy_start))
            cursor = max(cursor, busy_end)
        if cursor < end:
            free.append((cursor, end))
        needed = timedelta(minutes=duration_minutes)
        return {
            "slots": [
                {"start_at": slot_start, "end_at": slot_end}
                for slot_start, slot_end in free
                if slot_end - slot_start >= needed
            ]
        }

    # -- writing -------------------------------------------------------------------------

    async def create(self, payload: EventCreate) -> CalendarEvent:
        now = self.clock()
        event = CalendarEvent(
            **payload.model_dump(),
            id=uuid4(),
            created_at=now,
            updated_at=now,
        )
        await self.repository.insert(event)
        return event

    async def update(self, event_id: UUID, patch: EventUpdate) -> CalendarEvent:
        event = await self.get(event_id)
        update = patch.model_dump(exclude_unset=True)
        if "start_at" in update or "end_at" in update:
            raise CalendarError(
                409,
                "USE_RESCHEDULE",
                "Use the reschedule endpoints to move an event",
            )
        merged = event.model_dump()
        merged.update(update)
        merged["updated_at"] = self.clock()
        try:
            updated = CalendarEvent.model_validate(merged)
        except ValidationError as error:
            raise _safe_validation(error) from None
        await self.repository.update(updated)
        return updated

    async def cancel(self, event_id: UUID) -> CalendarEvent:
        event = await self.get(event_id)
        now = self.clock()
        event.status = "cancelled"
        event.updated_at = now
        await self.repository.update(event)
        if event.rrule and event.recurrence_parent_id is None:
            for child in await self.repository.list_children(event.id):
                if child.status != "cancelled":
                    child.status = "cancelled"
                    child.updated_at = now
                    await self.repository.update(child)
        return event

    async def hard_delete(self, event_id: UUID) -> None:
        if not self.allow_hard_delete:
            raise CalendarError(
                403,
                "HARD_DELETE_DISABLED",
                "Hard deletion is a local test-only operation; cancel the event instead",
            )
        event = await self.get(event_id)
        await self.repository.delete(event.id)

    async def add_exception(
        self, parent_id: UUID, payload: ExceptionCreate
    ) -> CalendarEvent:
        parent = await self.get(parent_id)
        if parent.recurrence_parent_id is not None or not parent.rrule:
            raise CalendarError(422, "NOT_RECURRING", "The event is not a recurring master")
        original = payload.original_start
        if not await self._is_occurrence(parent, original):
            raise CalendarError(404, "NOT_FOUND", "The instance does not exist")
        existing = await self.repository.get_child(parent.id, original)
        if existing is not None:
            raise CalendarError(409, "EXCEPTION_EXISTS", "The instance already has an exception")

        now = self.clock()
        data = parent.model_dump()
        duration = parent.end_at - parent.start_at
        data.update(
            id=uuid4(),
            rrule=None,
            recurrence_parent_id=parent.id,
            recurrence_instance_start=original,
            # Seat the row at the occurrence it overrides: a title-only override must keep the
            # instance's own window, or the overlap check drops it from that window.
            start_at=original,
            end_at=original + duration,
            created_at=now,
            updated_at=now,
        )
        if payload.action == "cancel":
            data["status"] = "cancelled"
        elif payload.override is not None:
            data.update(payload.override.model_dump(exclude_unset=True))
        try:
            exception = CalendarEvent.model_validate(data)
        except ValidationError as error:
            raise _safe_validation(error) from None
        await self.repository.insert(exception)
        return exception

    async def preview_reschedule(
        self, event_id: UUID, request: RescheduleRequest
    ) -> dict[str, Any]:
        event = await self.get(event_id)
        new_start = _utc(request.new_start_at)
        new_end = (
            _utc(request.new_end_at)
            if request.new_end_at is not None
            else new_start + (event.end_at - event.start_at)
        )
        if new_end <= new_start:
            raise CalendarError(422, "INVALID_RANGE", "end must be after start")
        conflicts = await self.find_conflicts(
            new_start, new_end, exclude_ids={event.id}
        )

        consequences: list[str] = []
        if not event.reschedulable:
            consequences.append("This event is marked non-reschedulable.")
        if event.timing == "fixed":
            consequences.append("This event has fixed timing.")
        if event.importance >= 4:
            consequences.append(f"This event has importance {event.importance}.")
        if event.hard_deadline_at is not None and new_end > event.hard_deadline_at:
            consequences.append("The new time ends after the hard deadline.")
        if conflicts:
            consequences.append(
                f"{len(conflicts)} existing event(s) overlap the new time."
            )
        if event.scheduling_windows and not any(
            window.start_at <= new_start and new_end <= window.end_at
            for window in event.scheduling_windows
        ):
            consequences.append("The new time is outside the scheduling windows.")

        return {
            "event": event,
            "proposed_start_at": new_start,
            "proposed_end_at": new_end,
            "conflicts": conflicts,
            "consequences": consequences,
            "requires_confirmation": bool(consequences),
        }

    async def reschedule(
        self, event_id: UUID, request: RescheduleRequest
    ) -> CalendarEvent:
        preview = await self.preview_reschedule(event_id, request)
        if preview["requires_confirmation"] and not request.confirmed_consequences:
            raise CalendarError(
                409,
                "CONFIRM_REQUIRED",
                "Rescheduling has consequences that must be confirmed",
                consequences=preview["consequences"],
                conflicts=[str(item.id) for item in preview["conflicts"]],
            )
        event = await self.get(event_id)
        event.start_at = preview["proposed_start_at"]
        event.end_at = preview["proposed_end_at"]
        event.updated_at = self.clock()
        await self.repository.update(event)
        return event

    # -- recurrence ----------------------------------------------------------------------

    async def _occurrences(
        self, candidates: list[CalendarEvent], window_start: datetime, window_end: datetime
    ) -> list[EventOccurrence]:
        masters = [
            item
            for item in candidates
            if item.rrule and item.recurrence_parent_id is None
        ]
        others = [item for item in candidates if not (item.rrule and item.recurrence_parent_id is None)]
        results: list[EventOccurrence] = []
        for event in others:
            if _overlaps(event.start_at, event.end_at, window_start, window_end):
                results.append(_occurrence(event, event.recurrence_instance_start))
        for master in masters:
            results.extend(await self._expand_master(master, window_start, window_end))
        # An exception can be reached both as a stored row and through its master's expansion.
        seen: set[tuple[UUID, datetime | None]] = set()
        unique: list[EventOccurrence] = []
        for item in results:
            key = (item.id, item.occurrence_start)
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    async def _expand_master(
        self, master: CalendarEvent, window_start: datetime, window_end: datetime
    ) -> list[EventOccurrence]:
        duration = master.end_at - master.start_at
        starts = _occurrence_starts(master, window_start, window_end)
        children = await self.repository.list_children(master.id)
        by_original = {
            child.recurrence_instance_start: child
            for child in children
            if child.recurrence_instance_start is not None
        }
        results: list[EventOccurrence] = []
        matched: set[datetime] = set()
        for start in starts:
            exception = by_original.get(start)
            if exception is not None:
                matched.add(start)
                if _overlaps(
                    exception.start_at, exception.end_at, window_start, window_end
                ):
                    results.append(_occurrence(exception, start))
            else:
                shifted = master.model_copy(
                    update={"start_at": start, "end_at": start + duration}
                )
                results.append(_occurrence(shifted, start))
        # An exception moved from outside the window into it still belongs to the window.
        for original, child in by_original.items():
            if original in matched:
                continue
            if _overlaps(child.start_at, child.end_at, window_start, window_end):
                results.append(_occurrence(child, original))
        return results

    async def _is_occurrence(self, master: CalendarEvent, instant: datetime) -> bool:
        return any(
            start == instant
            for start in _occurrence_starts(
                master, instant, instant + timedelta(seconds=1)
            )
        )

    # -- import / export -----------------------------------------------------------------

    def _export_dict(self, event: CalendarEvent) -> dict[str, Any]:
        data = event.model_dump(mode="json")
        data.update(data.pop("extra_json", {}))
        return data

    async def export_json(self) -> dict[str, Any]:
        return {
            "version": 1,
            "exported_at": self.clock().isoformat(),
            "events": [
                self._export_dict(event) for event in await self.repository.list_all()
            ],
        }

    async def import_json(self, document: Any) -> dict[str, int]:
        if (
            not isinstance(document, dict)
            or document.get("version") != 1
            or not isinstance(document.get("events"), list)
        ):
            raise CalendarError(400, "INVALID_IMPORT", "Expected a version 1 export document")
        events = [
            await self._imported_event(raw, status_code=400)
            for raw in document["events"]
        ]
        return await self._insert_imported(events)

    async def export_ics(self) -> str:
        from icalendar import Alarm, Calendar as VCalendar, Event as VEvent

        calendar = VCalendar()
        calendar.add("prodid", "-//AnotherMe//Calendar//EN")
        calendar.add("version", "2.0")
        now = self.clock()
        for event in await self.repository.list_all():
            vevent = VEvent()
            vevent.add("uid", str(event.id))
            vevent.add("dtstamp", now)
            vevent.add("summary", event.title)
            if event.description:
                vevent.add("description", event.description)
            if event.location:
                vevent.add("location", event.location)
            zone = ZoneInfo(event.timezone)
            if event.all_day:
                vevent.add("dtstart", event.start_at.astimezone(zone).date(), encode=True)
                vevent.add("dtend", event.end_at.astimezone(zone).date(), encode=True)
            else:
                vevent.add("dtstart", event.start_at)
                vevent.add("dtend", event.end_at)
            vevent.add("status", event.status.upper())
            if event.rrule:
                from icalendar.prop import vRecur

                vevent.add("rrule", vRecur.from_ical(event.rrule))
            if event.recurrence_instance_start is not None:
                vevent.add("recurrence-id", event.recurrence_instance_start)
            for minutes in event.reminders:
                alarm = Alarm()
                alarm.add("action", "DISPLAY")
                alarm.add("trigger", timedelta(minutes=-minutes))
                alarm.add("description", event.title)
                vevent.add_component(alarm)
            vevent.add(
                "x-anotherme-json",
                json.dumps(self._export_dict(event), ensure_ascii=False),
            )
            calendar.add_component(vevent)
        return calendar.to_ical().decode("utf-8")

    async def import_ics(self, text: str) -> dict[str, int]:
        from icalendar import Calendar as VCalendar

        try:
            calendar = VCalendar.from_ical(text)
        except Exception:
            raise CalendarError(400, "INVALID_IMPORT", "The file is not valid iCalendar") from None
        components = [
            component
            for component in calendar.walk()
            if getattr(component, "name", "") == "VEVENT"
        ]
        if not components:
            raise CalendarError(400, "INVALID_IMPORT", "The file has no events")

        payloads: list[tuple[Any, dict[str, Any] | None, UUID]] = []
        uid_to_id: dict[str, UUID] = {}
        for component in components:
            uid = str(component.get("uid") or "")
            payload = _decoded_payload(component)
            if payload is not None and payload.get("id"):
                try:
                    event_id = UUID(str(payload["id"]))
                except ValueError:
                    raise CalendarError(400, "INVALID_IMPORT", "An event id is not a UUID") from None
            elif _looks_like_uuid(uid):
                event_id = UUID(uid)
            else:
                event_id = uuid4()
            # Only a master names the series; an overridden instance must never win the UID.
            if component.get("recurrence-id") is None:
                uid_to_id.setdefault(uid, event_id)
            payloads.append((component, payload, event_id))

        events: list[CalendarEvent] = []
        for component, payload, event_id in payloads:
            raw: dict[str, Any]
            if payload is not None:
                raw = dict(payload)
                raw["id"] = str(event_id)
            else:
                raw = _from_ics_component(component)
                raw["id"] = str(event_id)
                uid = str(component.get("uid") or "")
                recurrence_id = component.get("recurrence-id")
                if recurrence_id is not None:
                    parent_id = uid_to_id.get(uid)
                    if parent_id is None:
                        raise CalendarError(
                            400, "INVALID_IMPORT", "An exception has no master event"
                        )
                    raw["recurrence_parent_id"] = str(parent_id)
                    raw["recurrence_instance_start"] = _ics_datetime(
                        recurrence_id.dt
                    ).isoformat()
                    raw["rrule"] = None
            events.append(await self._imported_event(raw, status_code=400))
        return await self._insert_imported(events)

    async def _imported_event(
        self, raw: Any, *, status_code: int
    ) -> CalendarEvent:
        if not isinstance(raw, dict):
            raise CalendarError(400, "INVALID_IMPORT", "Every event must be an object")
        known = {
            key: value
            for key, value in raw.items()
            if key in _KNOWN_FIELDS and key != "extra_json"
        }
        extras: dict[str, Any] = {}
        if isinstance(raw.get("extra_json"), dict):
            extras.update(raw["extra_json"])
        extras.update(
            {key: value for key, value in raw.items() if key not in _KNOWN_FIELDS}
        )
        known["extra_json"] = extras
        now = self.clock()
        known.setdefault("id", str(uuid4()))
        known.setdefault("created_at", now.isoformat())
        known.setdefault("updated_at", now.isoformat())
        try:
            return CalendarEvent.model_validate(known)
        except ValidationError as error:
            raise _safe_validation(error, status_code) from None

    async def _insert_imported(self, events: list[CalendarEvent]) -> dict[str, int]:
        imported = 0
        skipped = 0
        seen: set[UUID] = set()
        async with self.repository.db.transaction():
            for event in sorted(
                events, key=lambda item: item.recurrence_parent_id is not None
            ):
                if event.recurrence_parent_id is not None and (
                    await self.repository.get(event.recurrence_parent_id)
                ) is None:
                    raise CalendarError(
                        400, "INVALID_IMPORT", "An exception has no master event"
                    )
                if event.id in seen or await self.repository.get(event.id) is not None:
                    skipped += 1
                    continue
                seen.add(event.id)
                await self.repository.insert(event)
                imported += 1
        return {"imported": imported, "skipped": skipped}


def _matches(
    item: EventOccurrence,
    q: str | None,
    status: str | None,
    include_cancelled: bool,
) -> bool:
    if status is not None:
        if item.status != status:
            return False
    elif not include_cancelled and item.status == "cancelled":
        return False
    if q:
        needle = q.casefold()
        haystack = f"{item.title}\n{item.description}\n{item.location}".casefold()
        if needle not in haystack:
            return False
    return True


def _occurrence_starts(
    master: CalendarEvent, window_start: datetime, window_end: datetime
) -> list[datetime]:
    """UTC starts inside the window, bounded so a SECONDLY rule cannot explode."""
    zone = ZoneInfo(master.timezone)
    duration = master.end_at - master.start_at
    earliest = (window_start - duration).astimezone(zone)
    latest = window_end.astimezone(zone)
    rule = rrulestr(f"RRULE:{master.rrule}", dtstart=master.start_at.astimezone(zone))
    starts: list[datetime] = []
    for start in rule.xafter(earliest - timedelta(seconds=1), count=MAX_OCCURRENCES + 1, inc=True):
        if start > latest:
            break
        starts.append(start.astimezone(UTC))
    if len(starts) > MAX_OCCURRENCES:
        raise CalendarError(
            422,
            "RECURRENCE_TOO_LARGE",
            "The recurrence expands to too many occurrences in the requested window",
        )
    return starts


def _ics_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(0), tzinfo=UTC)
    raise ValueError("not a date or datetime")


def _decoded_payload(component: Any) -> dict[str, Any] | None:
    raw = component.get("x-anotherme-json")
    if raw is None:
        return None
    try:
        payload = json.loads(str(raw))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _looks_like_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _from_ics_component(component: Any) -> dict[str, Any]:
    """Map a plain RFC 5545 VEVENT onto the subset it can actually express."""
    summary = str(component.get("summary") or "").strip() or "Untitled"
    start_property = component.get("dtstart")
    if start_property is None:
        raise CalendarError(400, "INVALID_IMPORT", "An event has no start")
    start_value = start_property.dt
    end_property = component.get("dtend")
    all_day = not isinstance(start_value, datetime)
    if all_day:
        timezone_name = _calendar_timezone(component)
        start = datetime.combine(start_value, time(0), tzinfo=ZoneInfo(timezone_name))
        end_date = end_property.dt if end_property is not None else start_value
        end = datetime.combine(end_date, time(0), tzinfo=ZoneInfo(timezone_name))
    else:
        start = _ics_datetime(start_value)
        timezone_name = (
            str(start_value.tzinfo) if isinstance(start_value.tzinfo, ZoneInfo) else "UTC"
        )
        end = (
            _ics_datetime(end_property.dt)
            if end_property is not None
            else start + timedelta(hours=1)
        )
    status_value = str(component.get("status") or "CONFIRMED").lower()
    status = status_value if status_value in {"confirmed", "tentative", "cancelled"} else "confirmed"
    reminders: list[int] = []
    for subcomponent in getattr(component, "subcomponents", []):
        if getattr(subcomponent, "name", "") != "VALARM":
            continue
        trigger = subcomponent.get("trigger")
        delta = getattr(trigger, "dt", None)
        if isinstance(delta, timedelta):
            minutes = int(-delta.total_seconds() // 60)
            reminders.append(min(max(minutes, 0), 40320))
    rrule = component.get("rrule")
    data: dict[str, Any] = {
        "title": summary,
        "description": str(component.get("description") or ""),
        "location": str(component.get("location") or ""),
        "start_at": start.isoformat(),
        "end_at": end.isoformat(),
        "all_day": all_day,
        "timezone": timezone_name,
        "status": status,
        "reminders": sorted(set(reminders)),
        "rrule": rrule.to_ical().decode() if rrule is not None else None,
    }
    # Anything not mapped above is preserved as plain JSON instead of discarded.
    known_properties = {
        "SUMMARY", "DTSTART", "DTEND", "DESCRIPTION", "LOCATION", "STATUS",
        "RRULE", "RECURRENCE-ID", "UID", "DTSTAMP",
    }
    extras: dict[str, Any] = {}
    for name, value in component.property_items(recursive=False):
        key = name.upper()
        if key in known_properties:
            continue
        text_value = str(value)
        if key in extras:
            existing = extras[key]
            extras[key] = (
                existing if isinstance(existing, list) else [existing]
            ) + [text_value]
        else:
            extras[key] = text_value
    if extras:
        data["extra_json"] = extras
    return data


def _calendar_timezone(component: Any) -> str:
    for candidate in (component.get("x-wr-timezone"), component.get("tzid")):
        if candidate:
            name = str(candidate)
            try:
                ZoneInfo(name)
            except Exception:
                continue
            return name
    return "UTC"
