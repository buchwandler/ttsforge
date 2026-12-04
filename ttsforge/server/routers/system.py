"""System and runtime routes for the local API."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter

from ...application.serialization import json_value
from ..models import (
    AudiobookCapabilitiesResponseModel,
    RuntimeStatusResponseModel,
    SystemResponseModel,
)


def create_system_router(
    *,
    api_version: int,
    ttsforge_version: str | None,
    python_version: str,
    capabilities: dict[str, bool],
    audiobook_capabilities: Callable[[], object],
    runtime_status: Callable[[], dict[str, object]],
) -> APIRouter:
    router = APIRouter()

    @router.get("/system", response_model=SystemResponseModel)
    def system() -> dict[str, object]:
        return {
            "api_version": api_version,
            "ttsforge_version": ttsforge_version,
            "python_version": python_version,
            "capabilities": capabilities,
        }

    @router.get(
        "/system/capabilities",
        response_model=AudiobookCapabilitiesResponseModel,
    )
    def system_capabilities() -> object:
        return json_value(audiobook_capabilities())

    @router.get("/system/runtime", response_model=RuntimeStatusResponseModel)
    def system_runtime() -> dict[str, object]:
        return runtime_status()

    return router
