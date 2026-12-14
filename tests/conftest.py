from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from anotherme_app_sdk import AppDatabase, Config
from httpx import ASGITransport, AsyncClient

from calendar_app.db import load_migrations
from calendar_app.main import build_app

pytestmark = pytest.mark.anyio

#: What Core's reverse proxy adds after stripping any browser-supplied copy.
PROXY_HEADERS = {"x-anotherme-core-token": "proxy-token-not-secret"}


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only; the app has no trio requirement."""
    return "asyncio"


def make_config(tmp_path: Path) -> Config:
    return Config(
        app_id="io.anotherme.calendar",
        core_url="http://core:8000",
        app_token="app-token-not-secret",
        proxy_token="proxy-token-not-secret",
        root_path="/apps/io.anotherme.calendar/",
        data_dir=tmp_path,
    )


@dataclass
class Calendar:
    """A running app instance: its ASGI test client and the real SQLite database."""

    client: AsyncClient
    db: AppDatabase
    app: object


@dataclass
class _Running:
    client: AsyncClient
    db: AppDatabase


@pytest.fixture
async def calendar(tmp_path: Path) -> AsyncIterator[Calendar]:
    database = AppDatabase(tmp_path / "calendar.db")
    app = build_app(config=make_config(tmp_path), db=database, static_dir=None)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://calendar",
            headers=PROXY_HEADERS,
        ) as client:
            yield Calendar(client=client, db=database, app=app)
    await database.close()


@pytest.fixture
async def client(calendar: Calendar) -> AsyncClient:
    return calendar.client


@pytest.fixture
async def calendar_factory(
    tmp_path: Path,
) -> AsyncIterator[Callable[..., object]]:
    """Build extra independent app instances (fresh DBs) inside one test."""
    running: list[_Running] = []

    async def make(name: str, *, allow_hard_delete: bool = False) -> AsyncClient:
        directory = tmp_path / name
        directory.mkdir()
        database = AppDatabase(directory / "calendar.db")
        app = build_app(
            config=make_config(directory),
            db=database,
            static_dir=None,
            allow_hard_delete=allow_hard_delete,
        )
        # These helpers serve plain HTTP only (no MCP), so entering the ASGI lifespan
        # here would start the MCP session manager inside the test's cancel scope and
        # stop it in fixture teardown. Migrating directly keeps the scope in one place.
        await database.migrate(load_migrations())
        client = AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://calendar",
            headers=PROXY_HEADERS,
        )
        await client.__aenter__()
        running.append(_Running(client=client, db=database))
        return client

    yield make
    for entry in running:
        await entry.client.__aexit__(None, None, None)
        await entry.db.close()


def event_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "title": "Standup",
        "description": "Daily sync",
        "location": "Room 1",
        "start_at": "2026-03-02T09:00:00+00:00",
        "end_at": "2026-03-02T09:30:00+00:00",
        "all_day": False,
        "timezone": "Europe/Prague",
        "status": "confirmed",
        "reminders": [10],
        "importance": 3,
        "timing": "fixed",
        "reschedulable": True,
        "related_sources": [
            {
                "app_id": "io.anotherme.diary",
                "record_id": "entry-1",
                "url": "http://core/apps/io.anotherme.diary/entries/entry-1",
                "label": "Diary entry",
            }
        ],
        "related_people": [{"name": "Ada"}],
    }
    payload.update(overrides)
    return payload
