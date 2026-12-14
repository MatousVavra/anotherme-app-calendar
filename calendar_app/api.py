"""HTTP surface: the domain API plus the two internal endpoints Core reads."""

from __future__ import annotations

import json
from datetime import datetime
from uuid import UUID

from anotherme_app_sdk import AppDatabase, Config
from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from .google_sync import ConflictResolution, GoogleSyncService
from .models import EventCreate, EventUpdate, ExceptionCreate, RescheduleRequest
from .service import MAX_IMPORT_BYTES, CalendarService

CALENDAR_VERSION = "0.1.0"


def build_router(
    service: CalendarService,
    sync: GoogleSyncService,
    config: Config,
    db: AppDatabase,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/events")
    async def list_events(
        start: datetime | None = None,
        end: datetime | None = None,
        q: str | None = Query(default=None, max_length=200),
        event_status: str | None = Query(
            default=None,
            alias="status",
            pattern="^(confirmed|tentative|cancelled)$",
        ),
        include_cancelled: bool = False,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict:
        return await service.list_events(
            start=start,
            end=end,
            q=q,
            status=event_status,
            include_cancelled=include_cancelled,
            limit=limit,
            offset=offset,
        )

    @router.post("/api/v1/events", status_code=status.HTTP_201_CREATED)
    async def create_event(payload: EventCreate) -> object:
        return await service.create(payload)

    @router.get("/api/v1/events/{event_id}")
    async def get_event(
        event_id: UUID, occurrence_start: datetime | None = None
    ) -> object:
        return await service.get_occurrence(event_id, occurrence_start)

    @router.patch("/api/v1/events/{event_id}")
    async def update_event(event_id: UUID, payload: EventUpdate) -> object:
        return await service.update(event_id, payload)

    @router.delete("/api/v1/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_event(event_id: UUID, hard: bool = False) -> Response:
        if hard:
            await service.hard_delete(event_id)
        else:
            await service.cancel(event_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.post("/api/v1/events/{event_id}/reschedule/preview")
    async def preview_reschedule(event_id: UUID, payload: RescheduleRequest) -> dict:
        return await service.preview_reschedule(event_id, payload)

    @router.post("/api/v1/events/{event_id}/reschedule")
    async def reschedule(event_id: UUID, payload: RescheduleRequest) -> object:
        return await service.reschedule(event_id, payload)

    @router.post(
        "/api/v1/events/{event_id}/exceptions",
        status_code=status.HTTP_201_CREATED,
    )
    async def add_exception(event_id: UUID, payload: ExceptionCreate) -> object:
        return await service.add_exception(event_id, payload)

    @router.get("/api/v1/events/{event_id}/exceptions")
    async def list_exceptions(event_id: UUID) -> dict:
        return await service.list_exceptions(event_id)

    @router.get("/api/v1/availability")
    async def availability(
        start: datetime,
        end: datetime,
        duration_minutes: int = Query(ge=1, le=24 * 60),
    ) -> dict:
        return await service.availability(start, end, duration_minutes)

    @router.get("/api/v1/export.json")
    async def export_json() -> dict:
        return await service.export_json()

    @router.get("/api/v1/export.ics")
    async def export_ics() -> Response:
        return Response(
            content=await service.export_ics(), media_type="text/calendar"
        )

    @router.post("/api/v1/import/json")
    async def import_json(request: Request) -> dict:
        body = await _read_body(request)
        try:
            document = json.loads(body)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The import is not valid JSON",
            ) from None
        return await service.import_json(document)

    @router.post("/api/v1/import/ics")
    async def import_ics(request: Request) -> dict:
        body = await _read_body(request)
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The import is not UTF-8 text",
            ) from None
        return await service.import_ics(text)

    @router.get("/internal/config")
    async def internal_config() -> dict:
        return {
            "app_id": config.app_id,
            "calendar_version": CALENDAR_VERSION,
            "root_path": config.root_path,
            "data_dir": str(config.data_dir),
        }

    @router.get("/internal/migrations")
    async def internal_migrations() -> dict:
        return {"applied": await db.applied_versions()}

    # -- Google projection: local-only unless a provider is configured ---------------------

    @router.get("/api/v1/sync/google/status")
    async def google_status() -> dict:
        return await sync.status()

    @router.post("/api/v1/sync/google/import")
    async def google_import() -> dict:
        return await sync.import_changes()

    @router.post("/api/v1/sync/google/project/{event_id}")
    async def google_project(event_id: UUID) -> dict:
        return await sync.project(event_id)

    @router.delete("/api/v1/sync/google/project/{event_id}")
    async def google_unproject(event_id: UUID) -> dict:
        return await sync.unproject(event_id)

    @router.get("/api/v1/sync/google/conflicts")
    async def google_conflicts() -> dict:
        return await sync.conflicts()

    @router.post("/api/v1/sync/google/conflicts/{external_id}/resolve")
    async def google_resolve(external_id: str, payload: ConflictResolution) -> dict:
        return await sync.resolve(external_id, payload.resolution)

    return router


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_IMPORT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="The import exceeds 5 MiB",
        )
    body = await request.body()
    if len(body) > MAX_IMPORT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="The import exceeds 5 MiB",
        )
    return body
