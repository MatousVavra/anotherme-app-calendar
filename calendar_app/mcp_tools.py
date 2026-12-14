"""MCP tools: the assistant's read tools and approval-gated write tools.

Every write tool is registered without the read-only annotation, so Core's approval
policy treats it as requiring the user's confirmation. Reads are annotated read-only.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from anotherme_app_sdk import create_mcp, tool
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ValidationError

from .models import EventCreate, EventUpdate, RescheduleRequest
from .service import CalendarService


def _encode(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")  # type: ignore[union-attr]
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _dump(value: object) -> str:
    if hasattr(value, "model_dump_json"):
        return value.model_dump_json()  # type: ignore[union-attr]
    return json.dumps(value, default=_encode, ensure_ascii=False)


def _model(model: type[BaseModel], value: Any) -> Any:
    """Pydantic validation inside the tool: Core's bounded schema validator refuses $ref."""
    try:
        return model.model_validate(value)
    except ValidationError:
        raise ValueError(f"Invalid {model.__name__} arguments") from None


def create_calendar_mcp(service: CalendarService) -> FastMCP:
    mcp = create_mcp(
        "AnotherMe Calendar",
        instructions=(
            "Read and manage the user's calendar. Read tools are safe to call; every write "
            "tool changes the user's data and requires their approval."
        ),
    )

    @tool(mcp, read_only=True)
    async def calendar_agenda(start: datetime, end: datetime) -> str:
        """List calendar occurrences between two RFC 3339 instants (at most 370 days apart)."""
        return _dump(await service.list_events(start=start, end=end, limit=200))

    @tool(mcp, read_only=True)
    async def calendar_search(q: str, limit: int = 20) -> str:
        """Search events by title, description or location."""
        return _dump(await service.list_events(q=q, limit=min(max(limit, 1), 200)))

    @tool(mcp, read_only=True)
    async def calendar_availability(
        start: datetime, end: datetime, duration_minutes: int = 30
    ) -> str:
        """Find free slots of at least duration_minutes between two instants."""
        return _dump(await service.availability(start, end, duration_minutes))

    @tool(mcp)
    async def calendar_create_event(event: dict[str, Any]) -> str:
        """Create a calendar event. Changes the user's data; requires approval."""
        return _dump(await service.create(_model(EventCreate, event)))

    @tool(mcp)
    async def calendar_update_event(event_id: str, patch: dict[str, Any]) -> str:
        """Update fields of an event. Changes the user's data; requires approval."""
        return _dump(await service.update(UUID(event_id), _model(EventUpdate, patch)))

    @tool(mcp)
    async def calendar_reschedule_event(
        event_id: str, request: dict[str, Any]
    ) -> str:
        """Move an event. If the move has consequences, they are returned and nothing moves
        until the same call is made with confirmed_consequences=true. Requires approval."""
        target = UUID(event_id)
        request = _model(RescheduleRequest, request)
        if not request.confirmed_consequences:
            preview = await service.preview_reschedule(target, request)
            if preview["requires_confirmation"]:
                return _dump(
                    {
                        "requires_confirmation": True,
                        "moved": False,
                        "consequences": preview["consequences"],
                        "conflicts": [
                            item.model_dump(mode="json")
                            for item in preview["conflicts"]
                        ],
                        "event": preview["event"],
                    }
                )
        moved = await service.reschedule(target, request)
        return _dump(
            {"requires_confirmation": False, "moved": True, "consequences": [], "event": moved}
        )

    @tool(mcp)
    async def calendar_cancel_event(event_id: str) -> str:
        """Cancel an event; it is kept as history, never deleted. Requires approval."""
        return _dump(await service.cancel(UUID(event_id)))

    return mcp
