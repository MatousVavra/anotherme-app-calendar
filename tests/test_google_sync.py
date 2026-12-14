"""Google Calendar projection/sync against a fake provider; no real Google calls."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import httpx2
import pytest
from anotherme_app_sdk import AppDatabase
from httpx import AsyncClient

from calendar_app.google_sync import (
    GoogleSettings,
    HttpGoogleCalendarProvider,
    RemoteChanges,
    RemoteEvent,
    google_event_body,
)
from calendar_app.main import build_app
from calendar_app.service import CalendarError
from conftest import PROXY_HEADERS, event_payload, make_config

pytestmark = pytest.mark.anyio


class FakeGoogleCalendarProvider:
    """In-memory stand-in for the Google Calendar API; records every call."""

    def __init__(self) -> None:
        self.remote: dict[str, RemoteEvent] = {}
        self.calls: list[tuple] = []
        self.next_sync_token: str | None = "sync-token-1"

    async def list_changes(self, *, sync_token: str | None = None) -> RemoteChanges:
        self.calls.append(("list_changes", sync_token))
        return RemoteChanges(
            events=list(self.remote.values()), next_sync_token=self.next_sync_token
        )

    async def upsert_projection(self, event, external_id: str | None = None) -> RemoteEvent:
        self.calls.append(("upsert", str(event.id), external_id))
        external = external_id or f"google-{event.id}"
        body = google_event_body(event)
        body["id"] = external
        body["etag"] = f"etag-{len(self.calls)}"
        remote = RemoteEvent(external_id=external, etag=body["etag"], snapshot=body)
        self.remote[external] = remote
        return remote

    async def delete_projection(self, external_id: str) -> None:
        self.calls.append(("delete", external_id))
        self.remote.pop(external_id, None)


@asynccontextmanager
async def running_app(
    tmp_path: Path, *, provider: object | None = None
) -> AsyncIterator[AsyncClient]:
    database = AppDatabase(tmp_path / "calendar.db")
    app = build_app(
        config=make_config(tmp_path),
        db=database,
        static_dir=None,
        google_provider_factory=lambda: provider,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://calendar",
            headers=PROXY_HEADERS,
        ) as client:
            yield client
    await database.close()


async def create(client: AsyncClient, **overrides: object) -> dict:
    response = await client.post("/api/v1/events", json=event_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


async def test_local_only_by_default(tmp_path: Path) -> None:
    async with running_app(tmp_path) as client:
        status = (await client.get("/api/v1/sync/google/status")).json()
        assert status == {
            "provider": "google",
            "configured": False,
            "linked": 0,
            "conflicts": 0,
        }
        refused = await client.post("/api/v1/sync/google/import")
        assert refused.status_code == 409


async def test_projection_maps_supported_fields_and_keeps_unsupported_local(
    tmp_path: Path,
) -> None:
    fake = FakeGoogleCalendarProvider()
    async with running_app(tmp_path, provider=fake) as client:
        created = await create(
            client,
            title="Dentist",
            location="Clinic",
            reminders=[15],
            rrule="FREQ=WEEKLY;COUNT=3",
            importance=5,
            hard_deadline_at="2026-03-03T00:00:00+00:00",
            timing="fixed",
        )
        response = await client.post(
            f"/api/v1/sync/google/project/{created['id']}"
        )
        assert response.status_code == 200, response.text
        external_id = response.json()["external_id"]

    remote = fake.remote[external_id]
    assert remote.snapshot["summary"] == "Dentist"
    assert remote.snapshot["location"] == "Clinic"
    assert remote.snapshot["recurrence"] == ["RRULE:FREQ=WEEKLY;COUNT=3"]
    assert remote.snapshot["reminders"]["overrides"] == [
        {"method": "popup", "minutes": 15}
    ]
    assert (
        remote.snapshot["extendedProperties"]["private"]["anotherme_event_id"]
        == created["id"]
    )
    serialized = json.dumps(remote.snapshot)
    for unsupported in ("importance", "hard_deadline", "timing", "scheduling"):
        assert unsupported not in serialized


async def test_import_creates_local_records_from_remote(tmp_path: Path) -> None:
    fake = FakeGoogleCalendarProvider()
    fake.remote["g-1"] = RemoteEvent(
        external_id="g-1",
        etag="remote-etag-1",
        snapshot={
            "id": "g-1",
            "etag": "remote-etag-1",
            "summary": "Imported from Google",
            "start": {"dateTime": "2026-04-01T09:00:00Z", "timeZone": "UTC"},
            "end": {"dateTime": "2026-04-01T10:00:00Z", "timeZone": "UTC"},
            "status": "confirmed",
        },
    )
    async with running_app(tmp_path, provider=fake) as client:
        imported = await client.post("/api/v1/sync/google/import")
        assert imported.status_code == 200, imported.text
        assert imported.json() == {"created": 1, "conflicts": 0}

        listed = (await client.get("/api/v1/events")).json()
        assert [item["title"] for item in listed["items"]] == ["Imported from Google"]
        status = (await client.get("/api/v1/sync/google/status")).json()
        assert status["linked"] == 1


async def test_remote_change_becomes_reviewable_conflict_not_last_write_wins(
    tmp_path: Path,
) -> None:
    fake = FakeGoogleCalendarProvider()
    async with running_app(tmp_path, provider=fake) as client:
        created = await create(client, title="Local title")
        projected = (
            await client.post(f"/api/v1/sync/google/project/{created['id']}")
        ).json()
        external_id = projected["external_id"]

        fake.remote[external_id] = fake.remote[external_id].model_copy(
            update={
                "etag": "remote-etag-2",
                "snapshot": {
                    **fake.remote[external_id].snapshot,
                    "summary": "Remote rename",
                },
            }
        )
        imported = (await client.post("/api/v1/sync/google/import")).json()
        assert imported["conflicts"] == 1
        local = (await client.get(f"/api/v1/events/{created['id']}")).json()
        assert local["title"] == "Local title"

        conflicts = (await client.get("/api/v1/sync/google/conflicts")).json()
        assert conflicts["total"] == 1
        assert conflicts["items"][0]["remote_snapshot"]["summary"] == "Remote rename"
        assert conflicts["items"][0]["conflict_state"] == "needs_review"

        kept = await client.post(
            f"/api/v1/sync/google/conflicts/{external_id}/resolve",
            json={"resolution": "keep_local"},
        )
        assert kept.status_code == 200, kept.text
        assert (await client.get("/api/v1/sync/google/conflicts")).json()["total"] == 0
        local = (await client.get(f"/api/v1/events/{created['id']}")).json()
        assert local["title"] == "Local title"

        fake.remote[external_id] = fake.remote[external_id].model_copy(
            update={
                "etag": "remote-etag-3",
                "snapshot": {
                    **fake.remote[external_id].snapshot,
                    "summary": "Remote rename 2",
                },
            }
        )
        assert (await client.post("/api/v1/sync/google/import")).json()["conflicts"] == 1
        reimported = await client.post(
            f"/api/v1/sync/google/conflicts/{external_id}/resolve",
            json={"resolution": "reimport"},
        )
        assert reimported.status_code == 200, reimported.text
        local = (await client.get(f"/api/v1/events/{created['id']}")).json()
        assert local["title"] == "Remote rename 2"


async def test_resolve_requires_a_known_conflict(tmp_path: Path) -> None:
    fake = FakeGoogleCalendarProvider()
    async with running_app(tmp_path, provider=fake) as client:
        missing = await client.post(
            "/api/v1/sync/google/conflicts/nope/resolve",
            json={"resolution": "keep_local"},
        )
        assert missing.status_code == 404

        created = await create(client)
        projected = (
            await client.post(f"/api/v1/sync/google/project/{created['id']}")
        ).json()
        no_conflict = await client.post(
            f"/api/v1/sync/google/conflicts/{projected['external_id']}/resolve",
            json={"resolution": "keep_local"},
        )
        assert no_conflict.status_code == 409


async def test_unproject_removes_the_remote_projection_and_link(tmp_path: Path) -> None:
    fake = FakeGoogleCalendarProvider()
    async with running_app(tmp_path, provider=fake) as client:
        created = await create(client)
        projected = (
            await client.post(f"/api/v1/sync/google/project/{created['id']}")
        ).json()
        removed = await client.delete(
            f"/api/v1/sync/google/project/{created['id']}"
        )
        assert removed.status_code == 200, removed.text
        assert projected["external_id"] not in fake.remote
        assert (await client.get("/api/v1/sync/google/status")).json()["linked"] == 0


async def test_status_never_exposes_oauth_secret(tmp_path: Path) -> None:
    secret = "oauth-client-secret-value"
    settings = GoogleSettings(
        oauth_json=json.dumps(
            {
                "client_id": "client-id",
                "client_secret": secret,
                "refresh_token": f"{secret}-refresh",
            }
        )
    )
    provider = HttpGoogleCalendarProvider(settings)
    async with running_app(tmp_path, provider=provider) as client:
        response = await client.get("/api/v1/sync/google/status")
    assert response.status_code == 200
    assert secret not in response.text
    assert secret not in repr(settings)


async def test_http_provider_failure_never_leaks_oauth_secret() -> None:
    secret = "super-secret-client-value"
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.path)
        return httpx2.Response(401, json={"error": "invalid_client"})

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), **kwargs)

    provider = HttpGoogleCalendarProvider(
        GoogleSettings(
            oauth_json=json.dumps(
                {
                    "client_id": "client",
                    "client_secret": secret,
                    "refresh_token": "refresh",
                }
            ),
            token_uri="http://oauth.test/token",
        ),
        client_factory=factory,
    )
    with pytest.raises(CalendarError) as caught:
        await provider.list_changes()
    assert seen == ["/token"]
    assert secret not in json.dumps(caught.value.detail())


@pytest.mark.parametrize("expires_in", [None, 3600])
async def test_http_provider_reuses_the_access_token(
    expires_in: int | None,
) -> None:
    token_calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal token_calls
        if request.url.path == "/token":
            token_calls += 1
            body: dict[str, Any] = {"access_token": "access-not-secret"}
            if expires_in is not None:
                body["expires_in"] = expires_in
            return httpx2.Response(200, json=body)
        return httpx2.Response(200, json={"items": []})

    provider = HttpGoogleCalendarProvider(
        GoogleSettings(
            oauth_json=json.dumps(
                {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
            ),
            token_uri="http://oauth.test/token",
        ),
        client_factory=lambda **kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler), **kwargs
        ),
    )
    await provider.list_changes()
    await provider.list_changes()
    assert token_calls == 1


async def test_http_provider_refreshes_an_expired_access_token() -> None:
    token_calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal token_calls
        if request.url.path == "/token":
            token_calls += 1
            return httpx2.Response(
                200, json={"access_token": f"fresh-{token_calls}", "expires_in": 3600}
            )
        return httpx2.Response(200, json={"items": []})

    provider = HttpGoogleCalendarProvider(
        GoogleSettings(
            oauth_json=json.dumps(
                {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
            ),
            token_uri="http://oauth.test/token",
        ),
        client_factory=lambda **kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler), **kwargs
        ),
    )
    provider._token = "stale"
    provider._token_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    await provider.list_changes()

    assert token_calls == 1
    assert provider._token == "fresh-1"


async def test_http_provider_does_not_cache_a_failed_token_fetch() -> None:
    token_calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal token_calls
        if request.url.path == "/token":
            token_calls += 1
            return httpx2.Response(401, json={"error": "invalid_client"})
        return httpx2.Response(200, json={"items": []})

    provider = HttpGoogleCalendarProvider(
        GoogleSettings(
            oauth_json=json.dumps(
                {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
            ),
            token_uri="http://oauth.test/token",
        ),
        client_factory=lambda **kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler), **kwargs
        ),
    )
    for _attempt in range(2):
        with pytest.raises(CalendarError):
            await provider.list_changes()

    assert token_calls == 2


async def test_sync_token_is_stored_and_replayed(tmp_path: Path) -> None:
    fake = FakeGoogleCalendarProvider()
    async with running_app(tmp_path, provider=fake) as client:
        assert (await client.post("/api/v1/sync/google/import")).status_code == 200
        assert (await client.post("/api/v1/sync/google/import")).status_code == 200
    assert fake.calls == [("list_changes", None), ("list_changes", "sync-token-1")]


async def test_http_provider_pages_and_returns_the_sync_token() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/token":
            return httpx2.Response(200, json={"access_token": "access-not-secret"})
        seen.append(str(request.url))
        if "pageToken=p2" in str(request.url):
            return httpx2.Response(
                200,
                json={"items": [{"id": "g-2", "etag": "e2"}], "nextSyncToken": "final-token"},
            )
        return httpx2.Response(
            200,
            json={"items": [{"id": "g-1", "etag": "e1"}], "nextPageToken": "p2"},
        )

    provider = HttpGoogleCalendarProvider(
        GoogleSettings(
            oauth_json=json.dumps(
                {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
            ),
            token_uri="http://oauth.test/token",
        ),
        client_factory=lambda **kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler), **kwargs
        ),
    )
    changes = await provider.list_changes()
    assert [item.external_id for item in changes.events] == ["g-1", "g-2"]
    assert changes.next_sync_token == "final-token"
    assert len(seen) == 2
