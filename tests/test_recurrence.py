from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient

from conftest import Calendar, event_payload

pytestmark = pytest.mark.anyio

PRAGUE = ZoneInfo("Europe/Prague")


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def create(client: AsyncClient, **overrides: object) -> dict:
    response = await client.post("/api/v1/events", json=event_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


async def occurrences(client: AsyncClient, master: dict, start: str, end: str) -> list:
    response = await client.get(
        "/api/v1/events", params={"start": start, "end": end}
    )
    assert response.status_code == 200, response.text
    return [item for item in response.json()["items"] if item["id"] == master["id"]]


async def test_weekly_occurrences_expand_and_stay_unmaterialized(
    calendar: Calendar,
) -> None:
    client = calendar.client
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=10",
    )

    items = await occurrences(
        client, master, "2026-03-02T00:00:00+00:00", "2026-03-22T00:00:00+00:00"
    )
    assert len(items) == 3
    assert all(item["id"] == master["id"] for item in items)
    assert len({item["occurrence_start"] for item in items}) == 3

    row = await calendar.db.fetch_one("SELECT COUNT(*) AS n FROM events")
    assert row["n"] == 1


async def test_exception_cancel_hides_one_occurrence(client: AsyncClient) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=5",
    )
    before = await occurrences(
        client, master, "2026-03-02T00:00:00+00:00", "2026-03-22T00:00:00+00:00"
    )
    assert len(before) == 3

    second = before[1]["occurrence_start"]
    response = await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={"original_start": second, "action": "cancel"},
    )
    assert response.status_code == 201, response.text

    after = await occurrences(
        client, master, "2026-03-02T00:00:00+00:00", "2026-03-22T00:00:00+00:00"
    )
    assert len(after) == 2
    assert second not in {item["occurrence_start"] for item in after}


async def test_exception_override_replaces_occurrence_fields(
    client: AsyncClient,
) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=5",
    )
    before = await occurrences(
        client, master, "2026-03-02T00:00:00+00:00", "2026-03-22T00:00:00+00:00"
    )
    second = before[1]["occurrence_start"]

    response = await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={
            "original_start": second,
            "action": "override",
            "override": {
                "title": "Moved standup",
                "start_at": "2026-03-09T10:00:00+00:00",
                "end_at": "2026-03-09T11:00:00+00:00",
            },
        },
    )
    assert response.status_code == 201, response.text
    exception = response.json()

    items = (
        await client.get(
            "/api/v1/events",
            params={
                "start": "2026-03-02T00:00:00+00:00",
                "end": "2026-03-22T00:00:00+00:00",
            },
        )
    ).json()["items"]
    assert len(items) == 3
    moved = [item for item in items if item["id"] == exception["id"]]
    assert len(moved) == 1
    assert moved[0]["title"] == "Moved standup"
    masters = [item for item in items if item["id"] == master["id"]]
    assert second not in {item["occurrence_start"] for item in masters}

    listed = await client.get(f"/api/v1/events/{master['id']}/exceptions")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [exception["id"]]


async def test_title_only_exception_stays_in_its_own_window(
    client: AsyncClient,
) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+00:00",
        end_at="2026-03-02T10:00:00+00:00",
        rrule="FREQ=DAILY;COUNT=5",
    )
    response = await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={
            "original_start": "2026-03-03T09:00:00+00:00",
            "action": "override",
            "override": {"title": "Renamed only"},
        },
    )
    assert response.status_code == 201, response.text
    exception = response.json()
    assert parse(exception["start_at"]) == parse("2026-03-03T09:00:00+00:00")

    window = (
        await client.get(
            "/api/v1/events",
            params={
                "start": "2026-03-03T00:00:00+00:00",
                "end": "2026-03-04T00:00:00+00:00",
            },
        )
    ).json()["items"]
    assert exception["id"] in {item["id"] for item in window}


async def test_get_occurrence_materializes_one_instance(client: AsyncClient) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=5",
    )
    items = await occurrences(
        client, master, "2026-03-02T00:00:00+00:00", "2026-03-22T00:00:00+00:00"
    )
    second = items[1]["occurrence_start"]

    response = await client.get(
        f"/api/v1/events/{master['id']}", params={"occurrence_start": second}
    )
    assert response.status_code == 200, response.text
    assert parse(response.json()["start_at"]) == parse(second)

    missing = await client.get(
        f"/api/v1/events/{master['id']}",
        params={"occurrence_start": "2030-01-01T00:00:00+00:00"},
    )
    assert missing.status_code == 404


async def test_recurrence_window_is_bounded(client: AsyncClient) -> None:
    await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=100",
    )
    response = await client.get(
        "/api/v1/events",
        params={
            "start": "2026-01-01T00:00:00+00:00",
            "end": "2027-06-01T00:00:00+00:00",
        },
    )
    assert response.status_code == 422


async def test_secondly_rrule_is_bounded_not_hung(client: AsyncClient) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+00:00",
        end_at="2026-03-02T09:00:01+00:00",
        rrule="FREQ=SECONDLY",
    )
    response = await client.get(
        "/api/v1/events",
        params={
            "start": "2026-03-02T00:00:00+00:00",
            "end": "2026-03-03T00:00:00+00:00",
        },
    )
    assert response.status_code == 422
    assert master["rrule"] == "FREQ=SECONDLY"


async def test_monthly_recurrence_keeps_local_wall_clock_across_dst(
    client: AsyncClient,
) -> None:
    master = await create(
        client,
        start_at="2026-03-01T09:00:00+01:00",
        end_at="2026-03-01T10:00:00+01:00",
        timezone="Europe/Prague",
        rrule="FREQ=MONTHLY;COUNT=3",
    )
    items = await occurrences(
        client, master, "2026-03-01T00:00:00+00:00", "2026-06-01T00:00:00+00:00"
    )
    assert len(items) == 3
    local = [parse(item["start_at"]).astimezone(PRAGUE) for item in items]
    assert [value.hour for value in local] == [9, 9, 9]
    assert [value.day for value in local] == [1, 1, 1]
    # March 1 is CET (+01:00), April and May are CEST (+02:00): the UTC instant shifts.
    assert [value.utcoffset().total_seconds() / 3600 for value in local] == [1, 2, 2]


async def test_exception_moved_out_of_its_window_is_not_listed_there(
    client: AsyncClient,
) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+00:00",
        end_at="2026-03-02T10:00:00+00:00",
        rrule="FREQ=DAILY;COUNT=5",
    )
    response = await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={
            "original_start": "2026-03-03T09:00:00+00:00",
            "action": "override",
            "override": {
                "title": "Moved to June",
                "start_at": "2026-06-01T09:00:00+00:00",
                "end_at": "2026-06-01T10:00:00+00:00",
            },
        },
    )
    assert response.status_code == 201, response.text
    exception = response.json()

    march = (
        await client.get(
            "/api/v1/events",
            params={
                "start": "2026-03-02T00:00:00+00:00",
                "end": "2026-03-04T00:00:00+00:00",
            },
        )
    ).json()["items"]
    assert exception["id"] not in {item["id"] for item in march}

    june = (
        await client.get(
            "/api/v1/events",
            params={
                "start": "2026-06-01T00:00:00+00:00",
                "end": "2026-06-02T00:00:00+00:00",
            },
        )
    ).json()["items"]
    assert [item["id"] for item in june] == [exception["id"]]


async def test_malformed_rrule_is_rejected_without_echo(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/events", json=event_payload(rrule="FREQ=NEVER")
    )
    assert response.status_code == 422
    assert "FREQ=NEVER" not in response.text


async def test_exception_requires_a_real_occurrence(client: AsyncClient) -> None:
    master = await create(
        client,
        start_at="2026-03-02T09:00:00+01:00",
        end_at="2026-03-02T10:00:00+01:00",
        rrule="FREQ=WEEKLY;COUNT=3",
    )
    response = await client.post(
        f"/api/v1/events/{master['id']}/exceptions",
        json={
            "original_start": "2030-01-01T00:00:00+00:00",
            "action": "cancel",
        },
    )
    assert response.status_code == 404
