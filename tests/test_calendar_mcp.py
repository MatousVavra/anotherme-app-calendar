"""MCP surface over the real FastMCP Streamable HTTP ASGI server, in process."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from anotherme_app_sdk import AppDatabase
from fastapi import FastAPI
from httpx import AsyncClient
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from calendar_app.main import build_app
from conftest import event_payload, make_config

pytestmark = pytest.mark.anyio

T = TypeVar("T")

READ_TOOLS = {"calendar_agenda", "calendar_search", "calendar_availability"}
WRITE_TOOLS = {
    "calendar_create_event",
    "calendar_update_event",
    "calendar_reschedule_event",
    "calendar_cancel_event",
}

PROXY_HEADERS = {"x-anotherme-core-token": "proxy-token-not-secret"}


@asynccontextmanager
async def running_app(
    tmp_path: Path,
) -> AsyncIterator[tuple[FastAPI, AsyncClient, AppDatabase]]:
    database = AppDatabase(tmp_path / "calendar.db")
    app = build_app(config=make_config(tmp_path), db=database, static_dir=None)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://calendar",
            headers=PROXY_HEADERS,
        ) as client:
            yield app, client, database
    await database.close()


async def with_session(
    app: FastAPI, action: Callable[[ClientSession], Awaitable[T]]
) -> T:
    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", **kwargs
        )

    async with streamablehttp_client(
        "http://test/mcp/",
        headers={"Authorization": "Bearer proxy-token-not-secret"},
        httpx_client_factory=factory,
    ) as (read, write, _session_id):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await action(session)


async def call(
    app: FastAPI, name: str, arguments: dict[str, Any]
) -> dict[str, Any] | list:
    result = await with_session(app, lambda session: session.call_tool(name, arguments))
    assert result.isError is False, result
    return json.loads(result.content[0].text)


async def create(client: AsyncClient, **overrides: object) -> dict:
    response = await client.post("/api/v1/events", json=event_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


async def test_tools_expose_names_and_approval_metadata(tmp_path: Path) -> None:
    async with running_app(tmp_path) as (app, _client, _db):
        listed = await with_session(app, lambda session: session.list_tools())

    tools = {item.name: item for item in listed.tools}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    for name in READ_TOOLS:
        assert tools[name].annotations is not None
        assert tools[name].annotations.readOnlyHint is True
    for name in WRITE_TOOLS:
        assert tools[name].annotations is not None
        assert tools[name].annotations.readOnlyHint is False
    # Core's bounded MCP schema validator refuses $ref, so the Pydantic models are applied
    # inside the tool and the wire schema stays a plain object.
    create_schema = tools["calendar_create_event"].inputSchema
    assert create_schema["properties"]["event"]["type"] == "object"
    assert "$ref" not in json.dumps(create_schema)


async def test_create_tool_writes_through_the_real_api(tmp_path: Path) -> None:
    async with running_app(tmp_path) as (app, client, _db):
        created = await call(app, "calendar_create_event", {"event": event_payload()})
        assert created["title"] == "Standup"

        listed = (await client.get("/api/v1/events")).json()
        assert listed["total"] == 1
        assert listed["items"][0]["id"] == created["id"]


async def test_agenda_search_and_availability_are_read_only_views(tmp_path: Path) -> None:
    async with running_app(tmp_path) as (app, client, _db):
        await create(client, title="Dentist")

        agenda = await call(
            app,
            "calendar_agenda",
            {"start": "2026-03-01T00:00:00+00:00", "end": "2026-03-10T00:00:00+00:00"},
        )
        assert [item["title"] for item in agenda["items"]] == ["Dentist"]

        search = await call(app, "calendar_search", {"q": "dent"})
        assert [item["title"] for item in search["items"]] == ["Dentist"]

        availability = await call(
            app,
            "calendar_availability",
            {
                "start": "2026-03-02T09:00:00+00:00",
                "end": "2026-03-02T11:00:00+00:00",
                "duration_minutes": 30,
            },
        )
        assert len(availability["slots"]) == 1
        assert availability["slots"][0]["start_at"].startswith("2026-03-02T09:30")


async def test_reschedule_tool_reports_consequences_instead_of_moving(tmp_path: Path) -> None:
    async with running_app(tmp_path) as (app, client, _db):
        important = await create(
            client,
            title="Important",
            importance=5,
            start_at="2026-03-02T10:00:00+00:00",
            end_at="2026-03-02T11:00:00+00:00",
        )
        await create(
            client,
            title="Other",
            start_at="2026-03-02T10:30:00+00:00",
            end_at="2026-03-02T11:30:00+00:00",
        )

        preview = await call(
            app,
            "calendar_reschedule_event",
            {
                "event_id": important["id"],
                "request": {
                    "new_start_at": "2026-03-02T10:15:00+00:00",
                    "new_end_at": "2026-03-02T11:15:00+00:00",
                },
            },
        )
        assert preview["requires_confirmation"] is True
        assert preview["consequences"]
        unchanged = (await client.get(f"/api/v1/events/{important['id']}")).json()
        assert unchanged["start_at"] == important["start_at"]

        moved = await call(
            app,
            "calendar_reschedule_event",
            {
                "event_id": important["id"],
                "request": {
                    "new_start_at": "2026-03-02T10:15:00+00:00",
                    "new_end_at": "2026-03-02T11:15:00+00:00",
                    "confirmed_consequences": True,
                },
            },
        )
        assert moved["event"]["start_at"] != important["start_at"]


async def test_update_and_cancel_tools_never_hard_delete(tmp_path: Path) -> None:
    async with running_app(tmp_path) as (app, client, _db):
        created = await create(client)

        updated = await call(
            app,
            "calendar_update_event",
            {"event_id": created["id"], "patch": {"title": "Renamed"}},
        )
        assert updated["title"] == "Renamed"

        cancelled = await call(
            app, "calendar_cancel_event", {"event_id": created["id"]}
        )
        assert cancelled["status"] == "cancelled"
        still_there = await client.get(f"/api/v1/events/{created['id']}")
        assert still_there.status_code == 200


async def test_static_ui_shell_and_ui_config(tmp_path: Path) -> None:
    static = Path(__file__).resolve().parents[1] / "static"
    database = AppDatabase(tmp_path / "calendar.db")
    app = build_app(config=make_config(tmp_path), db=database, static_dir=static)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://calendar",
            headers=PROXY_HEADERS,
        ) as client:
            page = await client.get("/")
            script = await client.get("/app.js")
            stylesheet = await client.get("/app.css")
            ui_config = await client.get("/api/v1/ui/config")
    await database.close()

    assert page.status_code == 200
    for label in ("Day", "Week", "Month", "Agenda"):
        assert label in page.text
    assert 'id="event-form"' in page.text
    assert 'id="all_day"' in page.text
    assert script.status_code == 200 and "textContent" in script.text
    assert stylesheet.status_code == 200
    assert ui_config.json()["views"] == ["day", "week", "month", "agenda"]
