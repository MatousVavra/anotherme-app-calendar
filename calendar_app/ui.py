"""The app's web surface: a small static shell plus its bootstrap configuration."""

from __future__ import annotations

from anotherme_app_sdk import Config
from fastapi import APIRouter

VIEWS = ("day", "week", "month", "agenda")


def build_ui_router(config: Config) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/ui/config")
    async def ui_config() -> dict:
        return {
            "app_id": config.app_id,
            "root_path": config.root_path,
            "views": list(VIEWS),
        }

    return router
