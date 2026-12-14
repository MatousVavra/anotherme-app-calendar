"""Selective Google Calendar projection with reviewable conflicts.

Local records are authoritative. Google is a projection target: only the fields Google can
express are sent, everything else stays local, and a changed remote copy becomes a conflict
that a person resolves explicitly - never a silent last-write-wins overwrite. No Google
credential or token ever appears in a response, export or log line.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Callable, Literal, Protocol
from uuid import UUID, uuid4
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from .models import CalendarEvent
from .repository import CalendarRepository
from .service import CalendarError, CalendarService

GOOGLE_PROVIDER = "google"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_API_BASE = "https://www.googleapis.com/calendar/v3"
RESOLUTIONS = ("keep_local", "reimport", "manual")
# Google access tokens normally live an hour; without expires_in, assume a short life.
DEFAULT_TOKEN_TTL = timedelta(minutes=5)


class GoogleSettings(BaseModel):
    """Non-secret settings plus the OAuth document, which is never rendered."""

    model_config = ConfigDict(extra="forbid")

    oauth_json: str | None = Field(default=None, repr=False)
    calendar_id: str = "primary"
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    token_uri: str = DEFAULT_TOKEN_URI
    api_base: str = DEFAULT_API_BASE


class ConflictResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["keep_local", "reimport", "manual"]


class RemoteEvent(BaseModel):
    external_id: str
    etag: str | None = None
    snapshot: dict[str, Any] = Field(default_factory=dict)


class RemoteChanges(BaseModel):
    """One bounded batch plus the token for the next incremental call."""

    events: list[RemoteEvent] = Field(default_factory=list)
    next_sync_token: str | None = None


class GoogleCalendarProvider(Protocol):
    async def list_changes(self, *, sync_token: str | None = None) -> RemoteChanges: ...

    async def upsert_projection(
        self, event: CalendarEvent, external_id: str | None = None
    ) -> RemoteEvent: ...

    async def delete_projection(self, external_id: str) -> None: ...


def google_event_body(event: CalendarEvent) -> dict[str, Any]:
    """The subset of an event Google Calendar can express; nothing else is claimed synced."""
    zone = ZoneInfo(event.timezone)
    if event.all_day:
        start: dict[str, Any] = {"date": event.start_at.astimezone(zone).date().isoformat()}
        end: dict[str, Any] = {"date": event.end_at.astimezone(zone).date().isoformat()}
    else:
        start = {"dateTime": event.start_at.isoformat(), "timeZone": event.timezone}
        end = {"dateTime": event.end_at.isoformat(), "timeZone": event.timezone}
    body: dict[str, Any] = {
        "summary": event.title,
        "description": event.description,
        "location": event.location,
        "status": event.status,
        "start": start,
        "end": end,
        "extendedProperties": {"private": {"anotherme_event_id": str(event.id)}},
    }
    if event.reminders:
        body["reminders"] = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": m} for m in event.reminders],
        }
    if event.rrule:
        body["recurrence"] = [f"RRULE:{event.rrule}"]
    return body


def _snapshot_json(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, sort_keys=True, ensure_ascii=False)


def _google_time(value: dict[str, Any]) -> tuple[datetime, bool, str]:
    if "dateTime" in value:
        raw = str(value["dateTime"])
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        name = str(value.get("timeZone") or "UTC")
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            name = "UTC"
        return parsed.astimezone(UTC), False, name
    if "date" in value:
        day = date.fromisoformat(str(value["date"]))
        return datetime.combine(day, time(0), tzinfo=UTC), True, "UTC"
    raise CalendarError(400, "INVALID_IMPORT", "A Google event has no usable start")


def google_event_fields(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Map a Google event onto local fields; unsupported Google data is simply not adopted."""
    start, all_day, timezone_name = _google_time(snapshot.get("start") or {})
    end = (
        _google_time(snapshot.get("end") or {})[0]
        if snapshot.get("end")
        else start + (timedelta(days=1) if all_day else timedelta(hours=1))
    )
    if end <= start and not all_day:
        end = start + timedelta(hours=1)
    status_value = str(snapshot.get("status") or "confirmed").lower()
    status = (
        status_value
        if status_value in {"confirmed", "tentative", "cancelled"}
        else "confirmed"
    )
    reminders = [
        min(max(int(item.get("minutes", 0)), 0), 40320)
        for item in (snapshot.get("reminders") or {}).get("overrides") or []
        if isinstance(item, dict)
    ]
    rrule: str | None = None
    for line in snapshot.get("recurrence") or []:
        if isinstance(line, str) and line.upper().startswith("RRULE:"):
            rrule = line[6:]
            break
    return {
        "title": str(snapshot.get("summary") or "").strip() or "Untitled",
        "description": str(snapshot.get("description") or ""),
        "location": str(snapshot.get("location") or ""),
        "start_at": start,
        "end_at": end,
        "all_day": all_day,
        "timezone": timezone_name,
        "status": status,
        "reminders": sorted(set(reminders)),
        "rrule": rrule,
    }


class HttpGoogleCalendarProvider:
    """Real Google Calendar REST adapter; exercised in tests only through fakes."""

    def __init__(
        self,
        settings: GoogleSettings,
        *,
        client_factory: Callable[..., httpx2.AsyncClient] = httpx2.AsyncClient,
    ) -> None:
        self.settings = settings
        self._client_factory = client_factory
        self._token: str | None = None
        self._token_expires_at: datetime | None = None

    def _client(self) -> httpx2.AsyncClient:
        return self._client_factory(
            timeout=httpx2.Timeout(self.settings.timeout_seconds),
            follow_redirects=False,
        )

    async def _access_token(self) -> str:
        now = datetime.now(UTC)
        if (
            self._token is not None
            and self._token_expires_at is not None
            and now < self._token_expires_at
        ):
            return self._token
        if not self.settings.oauth_json:
            raise CalendarError(
                409, "GOOGLE_NOT_CONFIGURED", "Google Calendar sync is not configured"
            )
        try:
            oauth = json.loads(self.settings.oauth_json)
            client_id = oauth["client_id"]
            client_secret = oauth["client_secret"]
            refresh_token = oauth["refresh_token"]
        except (ValueError, KeyError, TypeError):
            raise CalendarError(
                409, "GOOGLE_NOT_CONFIGURED", "Google OAuth credentials are invalid"
            ) from None
        async with self._client() as client:
            response = await client.post(
                self.settings.token_uri,
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                },
            )
        if response.status_code != 200:
            raise CalendarError(
                502, "GOOGLE_UNAVAILABLE", "Google Calendar authentication failed"
            )
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        token = payload.get("access_token")
        if not token:
            raise CalendarError(
                502, "GOOGLE_UNAVAILABLE", "Google Calendar authentication failed"
            )
        ttl = DEFAULT_TOKEN_TTL
        expires_in = payload.get("expires_in")
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            ttl = timedelta(seconds=float(expires_in))
        self._token = str(token)
        self._token_expires_at = now + ttl
        return self._token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = await self._access_token()
        url = (
            f"{self.settings.api_base.rstrip('/')}/calendars/"
            f"{quote(self.settings.calendar_id, safe='')}{path}"
        )
        async with self._client() as client:
            response = await client.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}"},
                json=json_body,
                params=params,
            )
        if response.status_code >= 400:
            raise CalendarError(
                502, "GOOGLE_UNAVAILABLE", "Google Calendar could not be reached"
            )
        if response.status_code == 204:
            return {}
        try:
            payload = response.json()
        except ValueError:
            raise CalendarError(
                502, "GOOGLE_UNAVAILABLE", "Google Calendar returned an unusable answer"
            ) from None
        return payload if isinstance(payload, dict) else {}

    async def list_changes(self, *, sync_token: str | None = None) -> RemoteChanges:
        try:
            return await self._list_once(sync_token=sync_token)
        except CalendarError:
            if sync_token is None:
                raise
            # An expired sync token is answered with one full resync, never a partial view.
            return await self._list_once(sync_token=None)

    async def _list_once(self, *, sync_token: str | None) -> RemoteChanges:
        events: list[RemoteEvent] = []
        page_token: str | None = None
        next_sync_token: str | None = None
        for _page in range(40):
            params: dict[str, Any] = {
                "showDeleted": "true",
                "singleEvents": "false",
                "maxResults": 250,
            }
            if sync_token:
                params["syncToken"] = sync_token
            if page_token:
                params["pageToken"] = page_token
            payload = await self._request("GET", "/events", params=params)
            for item in payload.get("items") or []:
                if isinstance(item, dict) and item.get("id"):
                    events.append(
                        RemoteEvent(
                            external_id=str(item["id"]),
                            etag=item.get("etag"),
                            snapshot=item,
                        )
                    )
            page_token = payload.get("nextPageToken")
            next_sync_token = payload.get("nextSyncToken") or next_sync_token
            if not page_token:
                return RemoteChanges(events=events, next_sync_token=next_sync_token)
        raise CalendarError(
            502, "GOOGLE_UNAVAILABLE", "Google Calendar returned too many pages"
        )

    async def upsert_projection(
        self, event: CalendarEvent, external_id: str | None = None
    ) -> RemoteEvent:
        body = google_event_body(event)
        if external_id:
            payload = await self._request(
                "PATCH", f"/events/{quote(external_id, safe='')}", json_body=body
            )
        else:
            payload = await self._request("POST", "/events", json_body=body)
        if not payload.get("id"):
            raise CalendarError(
                502, "GOOGLE_UNAVAILABLE", "Google Calendar returned an unusable answer"
            )
        return RemoteEvent(
            external_id=str(payload["id"]),
            etag=payload.get("etag"),
            snapshot=payload,
        )

    async def delete_projection(self, external_id: str) -> None:
        await self._request("DELETE", f"/events/{quote(external_id, safe='')}")


class GoogleSyncService:
    """Projection and reviewable import around a provider resolved at call time."""

    def __init__(
        self,
        repository: CalendarRepository,
        service: CalendarService,
        provider_factory: Callable[[], GoogleCalendarProvider | None],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.service = service
        self.provider_factory = provider_factory
        self.clock = clock or (lambda: datetime.now(UTC))

    def _provider(self) -> GoogleCalendarProvider:
        provider = self.provider_factory()
        if provider is None:
            raise CalendarError(
                409, "GOOGLE_NOT_CONFIGURED", "Google Calendar sync is not configured"
            )
        return provider

    async def status(self) -> dict[str, Any]:
        configured = self.provider_factory() is not None
        return {
            "provider": GOOGLE_PROVIDER,
            "configured": configured,
            "linked": await self.repository.count_links(GOOGLE_PROVIDER),
            "conflicts": await self.repository.count_conflicts(GOOGLE_PROVIDER),
        }

    async def import_changes(self) -> dict[str, int]:
        provider = self._provider()
        changes = await provider.list_changes(
            sync_token=await self.repository.get_setting("google_sync_token")
        )
        now = self.clock()
        created = 0
        conflicts = 0
        for remote in changes.events:
            link = await self.repository.get_link(GOOGLE_PROVIDER, remote.external_id)
            if link is None:
                local_id = self._local_id_from_snapshot(remote.snapshot)
                existing = (
                    await self.repository.get(local_id) if local_id is not None else None
                )
                if existing is not None:
                    await self.repository.upsert_link(
                        event_id=existing.id,
                        provider=GOOGLE_PROVIDER,
                        external_id=remote.external_id,
                        etag=remote.etag,
                        snapshot_json=_snapshot_json(remote.snapshot),
                        conflict_state=None,
                        last_synced_at=now,
                    )
                else:
                    event = CalendarEvent(
                        **google_event_fields(remote.snapshot),
                        id=local_id or uuid4(),
                        created_at=now,
                        updated_at=now,
                    )
                    await self.repository.insert(event)
                    await self.repository.upsert_link(
                        event_id=event.id,
                        provider=GOOGLE_PROVIDER,
                        external_id=remote.external_id,
                        etag=remote.etag,
                        snapshot_json=_snapshot_json(remote.snapshot),
                        conflict_state=None,
                        last_synced_at=now,
                    )
                    created += 1
            elif link["etag"] != remote.etag or link["remote_snapshot_json"] != _snapshot_json(
                remote.snapshot
            ):
                await self.repository.update_link_state(
                    provider=GOOGLE_PROVIDER,
                    external_id=remote.external_id,
                    etag=remote.etag,
                    snapshot_json=_snapshot_json(remote.snapshot),
                    conflict_state="needs_review",
                    last_synced_at=now,
                )
                conflicts += 1
        if changes.next_sync_token:
            await self.repository.set_setting(
                "google_sync_token", changes.next_sync_token, now
            )
        return {"created": created, "conflicts": conflicts}

    async def project(self, event_id: Any) -> dict[str, Any]:
        provider = self._provider()
        event = await self.service.get(event_id)
        link = await self.repository.get_link_for_event(GOOGLE_PROVIDER, event.id)
        remote = await provider.upsert_projection(
            event, link["external_id"] if link is not None else None
        )
        await self.repository.upsert_link(
            event_id=event.id,
            provider=GOOGLE_PROVIDER,
            external_id=remote.external_id,
            etag=remote.etag,
            snapshot_json=_snapshot_json(remote.snapshot),
            conflict_state=None,
            last_synced_at=self.clock(),
        )
        return {
            "event_id": str(event.id),
            "external_id": remote.external_id,
            "synced": True,
        }

    async def unproject(self, event_id: Any) -> dict[str, Any]:
        provider = self._provider()
        event = await self.service.get(event_id)
        link = await self.repository.get_link_for_event(GOOGLE_PROVIDER, event.id)
        if link is None:
            raise CalendarError(404, "NOT_FOUND", "The event has no Google projection")
        await provider.delete_projection(link["external_id"])
        await self.repository.delete_link(GOOGLE_PROVIDER, link["external_id"])
        return {
            "event_id": str(event.id),
            "external_id": link["external_id"],
            "removed": True,
        }

    async def conflicts(self) -> dict[str, Any]:
        rows = await self.repository.list_conflicts(GOOGLE_PROVIDER)
        return {
            "items": [
                {
                    "external_id": row["external_id"],
                    "event_id": row["event_id"],
                    "conflict_state": row["conflict_state"],
                    "last_synced_at": row["last_synced_at"],
                    "remote_snapshot": json.loads(row["remote_snapshot_json"]),
                }
                for row in rows
            ],
            "total": len(rows),
        }

    async def resolve(self, external_id: str, resolution: str) -> dict[str, Any]:
        if resolution not in RESOLUTIONS:
            raise CalendarError(
                422, "INVALID_RESOLUTION", "resolution must be keep_local, reimport or manual"
            )
        link = await self.repository.get_link(GOOGLE_PROVIDER, external_id)
        if link is None:
            raise CalendarError(404, "NOT_FOUND", "No such Google link")
        if link["conflict_state"] is None:
            raise CalendarError(409, "NO_CONFLICT", "The link has no conflict to resolve")
        now = self.clock()
        event_id = link["event_id"]
        if resolution == "keep_local":
            await self.repository.update_link_state(
                provider=GOOGLE_PROVIDER,
                external_id=external_id,
                etag=link["etag"],
                snapshot_json=link["remote_snapshot_json"],
                conflict_state=None,
                last_synced_at=now,
            )
        elif resolution == "reimport":
            # An explicit conflict resolution adopts the remote copy; like a reschedule it is a
            # deliberate move, so it does not pass through the PATCH move guard.
            from pydantic import ValidationError

            snapshot = json.loads(link["remote_snapshot_json"])
            event = await self.service.get(UUID(event_id))
            merged = event.model_dump() | google_event_fields(snapshot)
            merged["updated_at"] = now
            try:
                adopted = CalendarEvent.model_validate(merged)
            except ValidationError:
                raise CalendarError(
                    422, "INVALID", "The remote event cannot be adopted"
                ) from None
            await self.repository.update(adopted)
            await self.repository.update_link_state(
                provider=GOOGLE_PROVIDER,
                external_id=external_id,
                etag=link["etag"],
                snapshot_json=link["remote_snapshot_json"],
                conflict_state=None,
                last_synced_at=now,
            )
        else:
            await self.repository.update_link_state(
                provider=GOOGLE_PROVIDER,
                external_id=external_id,
                etag=link["etag"],
                snapshot_json=link["remote_snapshot_json"],
                conflict_state="manual",
                last_synced_at=now,
            )
        return {
            "external_id": external_id,
            "event_id": event_id,
            "resolution": resolution,
            "conflict_state": None if resolution != "manual" else "manual",
        }

    def _local_id_from_snapshot(self, snapshot: dict[str, Any]) -> UUID | None:
        raw = (
            (snapshot.get("extendedProperties") or {})
            .get("private", {})
            .get("anotherme_event_id")
        )
        if not raw:
            return None
        try:
            return UUID(str(raw))
        except ValueError:
            return None
