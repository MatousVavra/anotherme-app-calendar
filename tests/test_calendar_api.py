from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

from conftest import event_payload

pytestmark = pytest.mark.anyio

PROXY_TOKEN = "proxy-token-not-secret"


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def create(client: AsyncClient, **overrides: object) -> dict:
    response = await client.post("/api/v1/events", json=event_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


async def test_create_and_get_round_trip_all_fields(client: AsyncClient) -> None:
    created = await create(client)

    UUID(created["id"])
    assert created["title"] == "Standup"
    assert created["reminders"] == [10]
    assert created["importance"] == 3
    assert created["related_sources"][0]["app_id"] == "io.anotherme.diary"
    assert created["related_people"][0]["name"] == "Ada"
    assert created["extra_json"] == {}
    assert created["created_at"] and created["updated_at"]

    got = await client.get(f"/api/v1/events/{created['id']}")
    assert got.status_code == 200
    body = got.json()
    assert body["id"] == created["id"]
    assert parse(body["start_at"]) == parse("2026-03-02T09:00:00+00:00")
    assert parse(body["end_at"]) == parse("2026-03-02T09:30:00+00:00")


async def test_create_rejects_end_not_after_start_without_echoing_input(
    client: AsyncClient,
) -> None:
    response = await client.post(
        "/api/v1/events",
        json=event_payload(
            title="SECRET-TITLE-VALUE",
            start_at="2026-03-02T09:00:00+00:00",
            end_at="2026-03-02T09:00:00+00:00",
        ),
    )

    assert response.status_code == 422
    assert "SECRET-TITLE-VALUE" not in response.text


async def test_all_day_event_allows_equal_dates_and_rejects_inverted_dates(
    client: AsyncClient,
) -> None:
    accepted = await client.post(
        "/api/v1/events",
        json=event_payload(
            all_day=True,
            start_at="2026-03-02T00:00:00+01:00",
            end_at="2026-03-02T00:00:00+01:00",
        ),
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["all_day"] is True

    inverted = await client.post(
        "/api/v1/events",
        json=event_payload(
            all_day=True,
            start_at="2026-03-03T00:00:00+01:00",
            end_at="2026-03-02T00:00:00+01:00",
        ),
    )
    assert inverted.status_code == 422


async def test_timezone_must_be_iana_and_is_not_echoed(client: AsyncClient) -> None:
    bad = await client.post(
        "/api/v1/events", json=event_payload(timezone="Mars/Olympus")
    )
    assert bad.status_code == 422
    assert "Mars/Olympus" not in bad.text

    good = await client.post(
        "/api/v1/events", json=event_payload(timezone="America/New_York")
    )
    assert good.status_code == 201, good.text


async def test_reminder_bounds(client: AsyncClient) -> None:
    for reminders in ([-1], [40321]):
        response = await client.post(
            "/api/v1/events", json=event_payload(reminders=reminders)
        )
        assert response.status_code == 422, reminders
    accepted = await client.post(
        "/api/v1/events", json=event_payload(reminders=[0, 40320])
    )
    assert accepted.status_code == 201, accepted.text


async def test_list_range_returns_only_overlapping_events(client: AsyncClient) -> None:
    early = await create(
        client,
        title="Early",
        start_at="2026-03-02T09:00:00+00:00",
        end_at="2026-03-02T10:00:00+00:00",
    )
    late = await create(
        client,
        title="Late",
        start_at="2026-03-02T12:00:00+00:00",
        end_at="2026-03-02T13:00:00+00:00",
    )
    await create(
        client,
        title="Tomorrow",
        start_at="2026-03-03T09:00:00+00:00",
        end_at="2026-03-03T10:00:00+00:00",
    )

    response = await client.get(
        "/api/v1/events",
        params={
            "start": "2026-03-02T08:00:00+00:00",
            "end": "2026-03-02T13:30:00+00:00",
        },
    )
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()["items"]]
    assert ids == [early["id"], late["id"]]


async def test_list_search_matches_title_description_and_location(
    client: AsyncClient,
) -> None:
    first = await create(client, title="Dentist")
    second = await create(client, title="Standup", description="Talk about the dentist")
    third = await create(client, title="Other", location="Dentist street 1")

    response = await client.get("/api/v1/events", params={"q": "dentist"})
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    assert ids == {first["id"], second["id"], third["id"]}

    narrowed = await client.get("/api/v1/events", params={"q": "standup"})
    assert [item["id"] for item in narrowed.json()["items"]] == [second["id"]]


async def test_list_status_and_include_cancelled(client: AsyncClient) -> None:
    confirmed = await create(client, title="Confirmed")
    cancelled = await create(client, title="Cancelled", status="cancelled")
    tentative = await create(client, title="Tentative", status="tentative")

    default = await client.get("/api/v1/events")
    assert {item["id"] for item in default.json()["items"]} == {
        confirmed["id"],
        tentative["id"],
    }

    with_cancelled = await client.get(
        "/api/v1/events", params={"include_cancelled": True}
    )
    assert {item["id"] for item in with_cancelled.json()["items"]} == {
        confirmed["id"],
        cancelled["id"],
        tentative["id"],
    }

    only_cancelled = await client.get("/api/v1/events", params={"status": "cancelled"})
    assert [item["id"] for item in only_cancelled.json()["items"]] == [cancelled["id"]]


async def test_pagination_bounds_and_pages(client: AsyncClient) -> None:
    for hour in (9, 10, 11):
        await create(
            client,
            title=f"Event {hour}",
            start_at=f"2026-03-02T{hour:02d}:00:00+00:00",
            end_at=f"2026-03-02T{hour:02d}:30:00+00:00",
        )

    first = await client.get("/api/v1/events", params={"limit": 2})
    assert first.status_code == 200
    body = first.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert len(body["items"]) == 2

    second = await client.get("/api/v1/events", params={"limit": 2, "offset": 2})
    assert len(second.json()["items"]) == 1

    for params in ({"limit": 0}, {"limit": 201}, {"offset": -1}):
        response = await client.get("/api/v1/events", params=params)
        assert response.status_code == 422, params


async def test_patch_updates_only_given_fields(client: AsyncClient) -> None:
    created = await create(client)

    response = await client.patch(
        f"/api/v1/events/{created['id']}", json={"title": "Renamed"}
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["title"] == "Renamed"
    assert updated["location"] == "Room 1"
    assert parse(updated["start_at"]) == parse(created["start_at"])


async def test_delete_cancels_by_default_and_keeps_record(client: AsyncClient) -> None:
    created = await create(client)

    response = await client.delete(f"/api/v1/events/{created['id']}")
    assert response.status_code == 204

    got = await client.get(f"/api/v1/events/{created['id']}")
    assert got.status_code == 200
    assert got.json()["status"] == "cancelled"


async def test_hard_delete_requires_explicit_local_flag(calendar_factory) -> None:
    local_default = await calendar_factory("default")
    created = (
        await local_default.post("/api/v1/events", json=event_payload())
    ).json()

    refused = await local_default.delete(
        f"/api/v1/events/{created['id']}", params={"hard": True}
    )
    assert refused.status_code == 403

    local = await calendar_factory("hard-delete", allow_hard_delete=True)
    created_here = (
        await local.post("/api/v1/events", json=event_payload(title="Disposable"))
    ).json()
    removed = await local.delete(
        f"/api/v1/events/{created_here['id']}", params={"hard": True}
    )
    assert removed.status_code == 204
    assert (await local.get(f"/api/v1/events/{created_here['id']}")).status_code == 404


async def test_availability_returns_free_slots(client: AsyncClient) -> None:
    await create(
        client,
        title="Busy",
        start_at="2026-03-02T10:00:00+00:00",
        end_at="2026-03-02T11:00:00+00:00",
    )

    response = await client.get(
        "/api/v1/availability",
        params={
            "start": "2026-03-02T09:00:00+00:00",
            "end": "2026-03-02T12:00:00+00:00",
            "duration_minutes": 30,
        },
    )
    assert response.status_code == 200
    slots = [
        (parse(slot["start_at"]), parse(slot["end_at"]))
        for slot in response.json()["slots"]
    ]
    assert [(start.hour, end.hour) for start, end in slots] == [(9, 10), (11, 12)]


async def test_reschedule_preview_and_confirmation_for_fixed_important_event(
    client: AsyncClient,
) -> None:
    important = await create(
        client,
        title="Important",
        importance=5,
        timing="fixed",
        start_at="2026-03-02T10:00:00+00:00",
        end_at="2026-03-02T11:00:00+00:00",
    )
    other = await create(
        client,
        title="Other",
        start_at="2026-03-02T10:30:00+00:00",
        end_at="2026-03-02T11:30:00+00:00",
    )

    preview = await client.post(
        f"/api/v1/events/{important['id']}/reschedule/preview",
        json={
            "new_start_at": "2026-03-02T10:15:00+00:00",
            "new_end_at": "2026-03-02T11:15:00+00:00",
        },
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["requires_confirmation"] is True
    assert other["id"] in {conflict["id"] for conflict in body["conflicts"]}
    assert body["consequences"]

    refused = await client.post(
        f"/api/v1/events/{important['id']}/reschedule",
        json={
            "new_start_at": "2026-03-02T10:15:00+00:00",
            "new_end_at": "2026-03-02T11:15:00+00:00",
        },
    )
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "CONFIRM_REQUIRED"

    moved = await client.post(
        f"/api/v1/events/{important['id']}/reschedule",
        json={
            "new_start_at": "2026-03-02T10:15:00+00:00",
            "new_end_at": "2026-03-02T11:15:00+00:00",
            "confirmed_consequences": True,
        },
    )
    assert moved.status_code == 200, moved.text
    assert parse(moved.json()["start_at"]) == parse("2026-03-02T10:15:00+00:00")


async def test_reschedule_of_flexible_unimportant_event_needs_no_confirmation(
    client: AsyncClient,
) -> None:
    flexible = await create(
        client,
        title="Flexible",
        importance=1,
        timing="flexible",
        start_at="2026-03-02T14:00:00+00:00",
        end_at="2026-03-02T14:30:00+00:00",
    )

    response = await client.post(
        f"/api/v1/events/{flexible['id']}/reschedule",
        json={
            "new_start_at": "2026-03-02T15:00:00+00:00",
            "new_end_at": "2026-03-02T15:30:00+00:00",
        },
    )
    assert response.status_code == 200, response.text
    assert parse(response.json()["start_at"]) == parse("2026-03-02T15:00:00+00:00")


async def test_export_import_json_round_trip(
    client: AsyncClient, calendar_factory
) -> None:
    master = await create(
        client,
        title="Weekly",
        rrule="FREQ=WEEKLY;COUNT=5",
        start_at="2026-03-02T09:00:00+00:00",
        end_at="2026-03-02T10:00:00+00:00",
    )
    await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={
            "original_start": "2026-03-09T09:00:00+00:00",
            "action": "cancel",
        },
    )
    all_day = await create(
        client,
        title="Holiday",
        all_day=True,
        start_at="2026-05-01T00:00:00+02:00",
        end_at="2026-05-01T00:00:00+02:00",
    )

    exported = await client.get("/api/v1/export.json")
    assert exported.status_code == 200
    document = exported.json()
    assert document["version"] == 1

    fresh = await calendar_factory("fresh")
    imported = await fresh.post("/api/v1/import/json", json=document)
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"] == len(document["events"])

    for event_id in (master["id"], all_day["id"]):
        original = (await client.get(f"/api/v1/events/{event_id}")).json()
        restored = (await fresh.get(f"/api/v1/events/{event_id}")).json()
        assert restored["title"] == original["title"]
        assert parse(restored["start_at"]) == parse(original["start_at"])
        assert restored["rrule"] == original["rrule"]
    exceptions = (
        await fresh.get(f"/api/v1/events/{master['id']}/exceptions")
    ).json()
    assert [item["status"] for item in exceptions["items"]] == ["cancelled"]


async def test_export_import_ics_round_trip(
    client: AsyncClient, calendar_factory
) -> None:
    created = await create(
        client,
        title="Weekly review",
        reminders=[15],
        rrule="FREQ=WEEKLY;COUNT=3",
    )

    exported = await client.get("/api/v1/export.ics")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/calendar")
    text = exported.text
    assert "BEGIN:VCALENDAR" in text
    assert "RRULE" in text
    assert "VALARM" in text

    fresh = await calendar_factory("fresh-ics")
    imported = await fresh.post(
        "/api/v1/import/ics",
        content=text.encode("utf-8"),
        headers={"content-type": "text/calendar"},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"] == 1

    restored = (await fresh.get(f"/api/v1/events/{created['id']}")).json()
    assert restored["title"] == "Weekly review"
    assert restored["rrule"] == "FREQ=WEEKLY;COUNT=3"
    assert restored["reminders"] == [15]


async def test_import_preserves_unknown_properties(
    client: AsyncClient, calendar_factory
) -> None:
    event_id = str(uuid4())
    document = {
        "version": 1,
        "events": [
            {
                "id": event_id,
                "title": "With extras",
                "start_at": "2026-03-02T09:00:00+00:00",
                "end_at": "2026-03-02T10:00:00+00:00",
                "x_custom": {"a": 1},
            }
        ],
    }

    fresh = await calendar_factory("fresh-extras")
    imported = await fresh.post("/api/v1/import/json", json=document)
    assert imported.status_code == 200, imported.text

    got = (await fresh.get(f"/api/v1/events/{event_id}")).json()
    assert got["extra_json"] == {"x_custom": {"a": 1}}

    exported = (await fresh.get("/api/v1/export.json")).json()
    assert exported["events"][0]["x_custom"] == {"a": 1}


async def test_import_rejects_oversized_payload(client: AsyncClient) -> None:
    oversized = b"x" * (5 * 1024 * 1024 + 1)
    response = await client.post(
        "/api/v1/import/json",
        content=oversized,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413


async def test_import_rejects_malformed_payloads(client: AsyncClient) -> None:
    bad_json = await client.post(
        "/api/v1/import/json",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert bad_json.status_code == 400

    bad_ics = await client.post(
        "/api/v1/import/ics",
        content=b"BEGIN:VCALENDAR\nnot really",
        headers={"content-type": "text/calendar"},
    )
    assert bad_ics.status_code == 400


async def test_internal_endpoints_require_proxy_token(client: AsyncClient) -> None:
    unauthenticated = await client.get("/internal/config")
    assert unauthenticated.status_code == 401

    headers = {"Authorization": f"Bearer {PROXY_TOKEN}"}
    config = await client.get("/internal/config", headers=headers)
    assert config.status_code == 200
    assert config.json()["app_id"] == "io.anotherme.calendar"

    migrations = await client.get("/internal/migrations", headers=headers)
    assert migrations.status_code == 200
    assert migrations.json()["applied"] == [
        "0001_initial",
        "0002_google_sync",
        "0003_reminder_deliveries",
    ]


def test_app_never_imports_core() -> None:
    root = Path(__file__).resolve().parents[1] / "calendar_app"
    forbidden = re.compile(
        r"^\s*(?:from|import)\s+(?:app|kernel|core|anotherme_platform)(?:\.[A-Za-z0-9_]+)*\b",
        re.MULTILINE,
    )
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if forbidden.search(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert offenders == []


async def test_patch_cannot_silently_move_an_event(client: AsyncClient) -> None:
    created = await create(client)
    moved = await client.patch(
        f"/api/v1/events/{created['id']}",
        json={
            "start_at": "2026-03-02T12:00:00+00:00",
            "end_at": "2026-03-02T13:00:00+00:00",
        },
    )
    assert moved.status_code == 409
    assert moved.json()["detail"]["code"] == "USE_RESCHEDULE"
    unchanged = (await client.get(f"/api/v1/events/{created['id']}")).json()
    assert parse(unchanged["start_at"]) == parse(created["start_at"])


async def test_patch_without_time_changes_still_works(client: AsyncClient) -> None:
    created = await create(client)
    response = await client.patch(
        f"/api/v1/events/{created['id']}", json={"importance": 4}
    )
    assert response.status_code == 200
    assert response.json()["importance"] == 4


async def test_ics_import_preserves_unknown_properties(client: AsyncClient) -> None:
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\n"
        "UID:11111111-1111-1111-1111-111111111111\n"
        "DTSTART:20260302T090000Z\nDTEND:20260302T100000Z\nSUMMARY:Imported\n"
        "X-CUSTOM-PROP:kept value\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    response = await client.post(
        "/api/v1/import/ics",
        content=ics.encode(),
        headers={"content-type": "text/calendar"},
    )
    assert response.status_code == 200, response.text
    event = (
        await client.get("/api/v1/events/11111111-1111-1111-1111-111111111111")
    ).json()
    assert event["extra_json"]["X-CUSTOM-PROP"] == "kept value"


async def test_ics_import_links_an_exception_listed_before_its_master(
    client: AsyncClient,
) -> None:
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:series-1\n"
        "RECURRENCE-ID:20260303T090000Z\n"
        "DTSTART:20260303T100000Z\nDTEND:20260303T110000Z\n"
        "SUMMARY:Moved instance\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:series-1\n"
        "DTSTART:20260302T090000Z\nDTEND:20260302T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3\nSUMMARY:Daily\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )
    response = await client.post(
        "/api/v1/import/ics",
        content=ics.encode(),
        headers={"content-type": "text/calendar"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"imported": 2, "skipped": 0}

    items = (await client.get("/api/v1/events")).json()["items"]
    master = next(item for item in items if item["rrule"])
    exception = next(item for item in items if item["recurrence_parent_id"])
    assert exception["recurrence_parent_id"] == master["id"]
    assert exception["id"] != exception["recurrence_parent_id"]


async def test_ics_import_of_an_exception_without_a_master_is_refused(
    client: AsyncClient,
) -> None:
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:series-1\n"
        "RECURRENCE-ID:20260303T090000Z\n"
        "DTSTART:20260303T100000Z\nDTEND:20260303T110000Z\n"
        "SUMMARY:Lonely instance\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )
    response = await client.post(
        "/api/v1/import/ics",
        content=ics.encode(),
        headers={"content-type": "text/calendar"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == {
        "code": "INVALID_IMPORT",
        "message": "An exception has no master event",
    }
    assert (await client.get("/api/v1/events")).json()["total"] == 0


async def test_json_import_stores_nothing_when_a_later_exception_is_orphaned(
    client: AsyncClient,
) -> None:
    master_id = str(uuid4())
    document = {
        "version": 1,
        "events": [
            {
                "id": master_id,
                "title": "Master",
                "start_at": "2026-03-02T09:00:00+00:00",
                "end_at": "2026-03-02T10:00:00+00:00",
                "rrule": "FREQ=DAILY;COUNT=3",
            },
            {
                "id": str(uuid4()),
                "title": "Orphan exception",
                "start_at": "2026-03-03T09:00:00+00:00",
                "end_at": "2026-03-03T10:00:00+00:00",
                "recurrence_parent_id": str(uuid4()),
                "recurrence_instance_start": "2026-03-03T09:00:00+00:00",
            },
        ],
    }
    response = await client.post("/api/v1/import/json", json=document)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "INVALID_IMPORT"
    assert (await client.get("/api/v1/events")).json()["total"] == 0
    assert (await client.get(f"/api/v1/events/{master_id}")).status_code == 404


async def test_json_import_of_an_orphan_exception_is_refused(client: AsyncClient) -> None:
    document = {
        "version": 1,
        "events": [
            {
                "id": str(uuid4()),
                "title": "Orphan exception",
                "start_at": "2026-03-02T09:00:00+00:00",
                "end_at": "2026-03-02T10:00:00+00:00",
                "recurrence_parent_id": str(uuid4()),
                "recurrence_instance_start": "2026-03-02T09:00:00+00:00",
            }
        ],
    }
    response = await client.post("/api/v1/import/json", json=document)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "INVALID_IMPORT"
    assert (await client.get("/api/v1/events")).json()["total"] == 0
