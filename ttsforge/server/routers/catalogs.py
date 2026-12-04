"""Catalog routes for the local API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...application import CatalogSelectionError
from ...application.serialization import json_value
from ..models import (
    EngineChoiceResponseModel,
    EngineOptionResponseModel,
    TargetChoiceResponseModel,
    VoiceChoiceResponseModel,
)


def create_catalog_router(catalog: Any) -> APIRouter:
    router = APIRouter()

    @router.get("/catalog/engines", response_model=list[EngineChoiceResponseModel])
    def engines() -> object:
        return json_value(catalog.engines())

    @router.get("/catalog/targets", response_model=list[TargetChoiceResponseModel])
    def targets(
        engine: str,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> object:
        return json_value(
            catalog.targets(
                engine=engine,
                language=language,
                offline=offline,
                refresh=refresh,
            )
        )

    @router.get("/catalog/voices", response_model=list[VoiceChoiceResponseModel])
    def voices(
        engine: str,
        target: str,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> object:
        target_views = catalog.targets(
            engine=engine,
            language=language,
            offline=offline,
            refresh=refresh,
        )
        selected = next((item for item in target_views if item.id == target), None)
        if selected is None:
            raise CatalogSelectionError(
                f"Target {target!r} is not available for engine {engine!r}."
            )
        return json_value(
            catalog.voices(
                engine=engine,
                target=target,
                language=language,
                offline=offline,
                refresh=refresh,
            )
        )

    @router.get(
        "/catalog/engine-options", response_model=list[EngineOptionResponseModel]
    )
    def engine_options(engine: str, target: str | None = None) -> object:
        return json_value(catalog.engine_options(engine, target=target))

    return router
