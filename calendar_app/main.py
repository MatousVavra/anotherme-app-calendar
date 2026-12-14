"""Composition root: build the Calendar FastAPI app around the shared SDK shell."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

from anotherme_app_sdk import (
    AppDatabase,
    Config,
    CoreClient,
    create_app as sdk_create_app,
)
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api import build_router
from .db import load_migrations
from .google_sync import (
    GoogleCalendarProvider,
    GoogleSettings,
    GoogleSyncService,
    HttpGoogleCalendarProvider,
)
from .mcp_tools import create_calendar_mcp
from .reminders import ReminderWorker
from .repository import CalendarRepository
from .service import CalendarError, CalendarService
from .ui import build_ui_router

DEFAULT_STATIC_DIR = Path("/app/static")


def _calendar_error_handler(_request: Request, exc: CalendarError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


def _default_google_provider_factory() -> GoogleCalendarProvider | None:
    """Local-only unless Core supplies an OAuth document through the environment."""
    oauth_json = os.environ.get("GOOGLE_OAUTH_JSON") or os.environ.get(
        "ANOTHERME_CALENDAR_GOOGLE_OAUTH_JSON"
    )
    if not oauth_json:
        return None
    try:
        timeout = float(
            os.environ.get("GOOGLE_TIMEOUT_SECONDS")
            or os.environ.get("ANOTHERME_CALENDAR_GOOGLE_TIMEOUT_SECONDS", "15")
        )
    except ValueError:
        timeout = 15.0
    settings = GoogleSettings(
        oauth_json=oauth_json,
        calendar_id=os.environ.get("GOOGLE_CALENDAR_ID")
        or os.environ.get("ANOTHERME_CALENDAR_GOOGLE_CALENDAR_ID", "primary"),
        timeout_seconds=timeout,
    )
    return HttpGoogleCalendarProvider(settings)


def build_app(
    *,
    config: Config | None = None,
    db: AppDatabase | None = None,
    static_dir: str | Path | None = DEFAULT_STATIC_DIR,
    allow_hard_delete: bool = False,
    google_provider_factory: Callable[[], GoogleCalendarProvider | None] | None = None,
    start_reminders: bool = True,
    reminder_worker: ReminderWorker | None = None,
) -> FastAPI:
    resolved = config if config is not None else Config.from_env()
    database = db if db is not None else AppDatabase(resolved.data_dir / "calendar.db")
    repository = CalendarRepository(database)
    service = CalendarService(repository, allow_hard_delete=allow_hard_delete)
    provider_factory = (
        google_provider_factory
        if google_provider_factory is not None
        else _default_google_provider_factory
    )
    sync = GoogleSyncService(repository, service, provider_factory)
    reminders = (
        reminder_worker
        if reminder_worker is not None
        else ReminderWorker(repository, CoreClient(resolved))
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await database.migrate(load_migrations())
        if start_reminders:
            reminders.start()
        try:
            yield
        finally:
            if start_reminders:
                await reminders.stop()

    app = sdk_create_app(
        "AnotherMe Calendar",
        config=resolved,
        routes=(
            build_router(service, sync, resolved, database),
            build_ui_router(resolved),
        ),
        mcp_factory=lambda: create_calendar_mcp(service),
        db=database,
        lifespan=lifespan,
        static_dir=static_dir,
    )
    app.add_exception_handler(CalendarError, _calendar_error_handler)
    return app


def create_app() -> FastAPI:
    """Uvicorn factory used by the production image."""
    return build_app(
        allow_hard_delete=os.environ.get("ANOTHERME_CALENDAR_ALLOW_HARD_DELETE") == "1"
    )
