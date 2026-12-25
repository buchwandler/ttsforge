"""Read-only speech inventory and transient synthesis routes."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from fastapi import APIRouter, Response

from ...application.errors import InputValidationError, WorkflowFailureError
from ...readio_backend import ReadioAPI as readio_api
from ...readio_backend import normalize_readio_error
from ..models import (
    SpeechInventoryRequestModel,
    SpeechInventoryResponseModel,
    SpeechSynthesizeRequestModel,
)
from ..pronunciation_assets import PronunciationAssetStore
from ..requests import (
    readio_speak_request,
    readio_speech_inventory_request,
    request_path,
)

_Result = TypeVar("_Result")


def create_speech_router(
    readio: readio_api.Readio, assets: PronunciationAssetStore
) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/profiles/speech/inventory",
        response_model=SpeechInventoryResponseModel,
    )
    def inventory_speech(body: SpeechInventoryRequestModel) -> object:
        source = _readable_source(body.source)
        inspection = _readio_call(
            lambda: readio.inspect_source(source),
            category="source inspection failure",
        )
        if inspection.kind != "document":
            raise InputValidationError(
                "This source is a book. Use the audiobook workflow through "
                "POST /api/v1/sources/inspect and POST /api/v1/jobs."
            )
        request = _readio_call(
            lambda: readio_speech_inventory_request(body),
            category="speech inventory request validation",
        )
        result = _readio_call(
            lambda: readio.inventory_speech_replacements(request),
            category="speech inventory failure",
        )
        serialized = readio_api.speech_inventory_to_dict(result)
        return serialized["result"]

    @router.post(
        "/speech/synthesize",
        response_class=Response,
        responses={
            200: {
                "description": "Synthesized PCM WAV audio.",
                "content": {
                    "audio/wav": {"schema": {"type": "string", "format": "binary"}}
                },
            }
        },
    )
    def synthesize_speech(body: SpeechSynthesizeRequestModel) -> Response:
        try:
            request = readio_speak_request(body, assets=assets)
            result = readio.synthesize(request)
            audio = result.audio.to_wav_bytes()
        except Exception as error:
            normalized = normalize_readio_error(
                error,
                category="speech synthesis failure",
            )
            if normalized is not None:
                raise normalized from error
            if isinstance(error, (FileNotFoundError, ValueError)):
                raise InputValidationError(str(error)) from error
            raise WorkflowFailureError(
                "Transient speech synthesis failed.",
                category="speech synthesis failure",
            ) from error
        return Response(
            content=audio,
            media_type="audio/wav",
            headers={
                "X-TTSForge-Sample-Rate": str(result.audio.sample_rate),
                "X-TTSForge-Channels": str(result.audio.channels),
                "X-TTSForge-Duration": f"{result.audio.duration_seconds:.3f}",
            },
        )

    return router


def _readable_source(value: str) -> Path:
    path = request_path(value)
    if not path.is_file() or not os.access(path, os.R_OK):
        raise InputValidationError(f"Source must be a readable file: {path}.")
    return path


def _readio_call(action: Callable[[], _Result], *, category: str) -> _Result:
    try:
        return action()
    except Exception as error:
        normalized = normalize_readio_error(error, category=category)
        if normalized is not None:
            raise normalized from error
        if isinstance(error, (FileNotFoundError, ValueError)):
            raise InputValidationError(str(error)) from error
        raise WorkflowFailureError(
            "Speech inventory failed.",
            category="speech inventory failure",
        ) from error
