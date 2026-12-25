"""Catalog and managed pronunciation-asset routes for the local API."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, HTTPException, UploadFile

from ...application import CatalogSelectionError, InputValidationError
from ...application.serialization import json_value
from ..models import (
    EngineChoiceResponseModel,
    EngineOptionResponseModel,
    PronunciationAssetResponseModel,
    PronunciationCatalogResponseModel,
    TargetChoiceResponseModel,
    VoiceChoiceResponseModel,
)
from ..pronunciation_assets import PronunciationAssetStore, redact_server_path_text


def create_catalog_router(
    catalog: Any,
    assets: PronunciationAssetStore,
    *,
    max_pronunciation_upload_bytes: int,
) -> APIRouter:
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

    @router.get("/catalog/lexicons", response_model=PronunciationCatalogResponseModel)
    def lexicons(
        engine: str,
        language: str | None = None,
        target: str | None = None,
        offline: bool = False,
        refresh: bool = False,
        preference: Literal["auto", "installed-only"] = "auto",
    ) -> object:
        result = catalog.list_lexicons(
            engine=engine,
            language=language,
            target=target,
            offline=offline,
            refresh=refresh,
            preference=preference,
        )
        return _without_paths(json_value(result))

    @router.get("/catalog/lexicons/inspect", response_model=dict[str, object])
    def inspect_lexicon(
        selector: str,
        engine: str,
        language: str | None = None,
        target: str | None = None,
        offline: bool = False,
        refresh: bool = False,
        preference: Literal["auto", "installed-only"] = "auto",
    ) -> object:
        result = catalog.inspect_lexicon(
            selector,
            engine=engine,
            language=language,
            target=target,
            offline=offline,
            refresh=refresh,
            preference=preference,
        )
        return _without_paths(json_value(result))

    @router.post(
        "/catalog/g2lex-files",
        response_model=PronunciationAssetResponseModel,
        status_code=201,
    )
    async def upload_g2lex_file(
        engine: str,
        file: Annotated[UploadFile, File()],
    ) -> object:
        content = bytearray()
        try:
            while chunk := await file.read(1024 * 1024):
                content.extend(chunk)
                if len(content) > max_pronunciation_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail="Pronunciation asset exceeds the upload limit.",
                    )
            asset = assets.create(
                file.filename,
                bytes(content),
                engine=engine,
                inspect=lambda path: catalog.inspect_lexicon_file(path, engine=engine),
            )
            return _without_paths(asset.to_dict())
        finally:
            await file.close()

    @router.get(
        "/catalog/g2lex-files/{asset_id}/inspect",
        response_model=PronunciationAssetResponseModel,
    )
    def inspect_g2lex_file(asset_id: str, engine: str | None = None) -> object:
        asset = assets.get(asset_id)
        selected_engine = engine or asset.engine
        inspection = catalog.inspect_lexicon_file(asset.path, engine=selected_engine)
        result = _without_paths(json_value(inspection))
        if not isinstance(result, dict):
            raise InputValidationError("G2Lex inspection returned an invalid record.")
        return {
            **result,
            "asset_id": asset.asset_id,
            "filename": asset.filename,
            "size": asset.size,
            "sha256": asset.sha256,
            "engine": selected_engine,
            "created_at": asset.created_at,
        }

    return router


def _without_paths(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: _without_paths(item)
            for key, item in value.items()
            if key.casefold() not in {"path", "server_path", "absolute_path"}
        }
    if isinstance(value, list):
        return [_without_paths(item) for item in value]
    if isinstance(value, str):
        return redact_server_path_text(value)
    return value
