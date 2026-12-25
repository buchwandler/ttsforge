"""Voice and Speech Replacement Profile routes."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from fastapi import APIRouter

from ...application.errors import InputValidationError, OperationConflictError
from ...application.serialization import json_value
from ...readio_backend import ReadioAPI as readio_api
from ...readio_backend import normalize_readio_error
from ..models import (
    DocumentVoiceProfileCreateRequest,
    SpeechReplacementProfileInspectRequest,
    SpeechReplacementProfileResponseModel,
    SpeechReplacementProfileSaveRequest,
    VoiceProfileCreateRequest,
    VoiceProfileInspectRequest,
    VoiceProfileResponseModel,
)
from ..pronunciation_assets import PronunciationAssetStore, redact_server_path_text
from ..requests import (
    readio_document_profile_request,
    readio_speech_replacement_request,
    readio_voice_profile_request,
    request_path,
)

_Result = TypeVar("_Result")


def create_profile_router(
    readio: readio_api.Readio, assets: PronunciationAssetStore
) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/profiles/voice/inspect",
        response_model=VoiceProfileResponseModel,
    )
    def inspect_voice_profile(body: VoiceProfileInspectRequest) -> object:
        profile = _readio_call(
            lambda: readio.inspect_voice_profile(request_path(body.path)),
            category="Voice Profile inspection failure",
        )
        return _voice_profile_response(profile, assets)

    @router.post(
        "/profiles/voice",
        response_model=VoiceProfileResponseModel,
        status_code=201,
    )
    def create_voice_profile(body: VoiceProfileCreateRequest) -> object:
        request = readio_voice_profile_request(body, assets=assets)
        output = request_path(body.output)
        _ensure_replace_flag(output, body.replace)
        _readio_call(
            lambda: readio_api.create_profile(**request),
            category="Voice Profile creation failure",
        )
        profile = _readio_call(
            lambda: readio.inspect_voice_profile(output),
            category="Voice Profile inspection failure",
        )
        return _voice_profile_response(profile, assets)

    @router.post(
        "/profiles/voice/document",
        response_model=VoiceProfileResponseModel,
        status_code=201,
    )
    def create_document_voice_profile(
        body: DocumentVoiceProfileCreateRequest,
    ) -> object:
        source = request_path(body.source)
        if not source.is_file() or not os.access(source, os.R_OK):
            raise InputValidationError(f"Source must be a readable file: {source}.")
        request = readio_document_profile_request(body, assets=assets)
        output = request_path(body.output)
        _ensure_replace_flag(output, body.replace)
        _readio_call(
            lambda: readio.create_document_profile(**request),
            category="Voice Profile creation failure",
        )
        profile = _readio_call(
            lambda: readio.inspect_voice_profile(output),
            category="Voice Profile inspection failure",
        )
        return _voice_profile_response(profile, assets)

    @router.post(
        "/profiles/speech/inspect",
        response_model=SpeechReplacementProfileResponseModel,
    )
    def inspect_speech_profile(
        body: SpeechReplacementProfileInspectRequest,
    ) -> object:
        profile = _readio_call(
            lambda: readio.inspect_speech_replacement_profile(request_path(body.path)),
            category="Speech Replacement Profile inspection failure",
        )
        return _speech_profile_response(profile)

    @router.put(
        "/profiles/speech",
        response_model=SpeechReplacementProfileResponseModel,
    )
    def save_speech_profile(body: SpeechReplacementProfileSaveRequest) -> object:
        _ensure_replace_flag(request_path(body.path), body.replace)
        profile = _readio_call(
            lambda: readio.save_speech_replacement_profile(
                readio_speech_replacement_request(body)
            ),
            category="Speech Replacement Profile save failure",
        )
        return _speech_profile_response(profile)

    return router


def _voice_profile_response(
    profile: readio_api.VoiceProfileInspection,
    assets: PronunciationAssetStore,
) -> dict[str, object]:
    return {
        "path": str(profile.path),
        "profile_id": profile.profile_id,
        "default_role": profile.default_role,
        "roles": [
            {
                "role": role.role,
                "engine": role.engine,
                "target": role.target,
                "language": role.language,
                "voice": role.voice,
                "speaker": role.speaker,
                "options": _strip_profile_paths(json_value(role.options), assets),
                "binding_details": _strip_profile_paths(
                    json_value(role.binding_details), assets
                ),
            }
            for role in profile.roles
        ],
    }


def _strip_profile_paths(value: object, assets: PronunciationAssetStore) -> object:
    if isinstance(value, dict):
        sanitized: dict[str, object] = {}
        for key, item in value.items():
            folded = key.casefold()
            if folded in {"path", "server_path", "absolute_path"}:
                continue
            if folded == "g2lex_files" and isinstance(item, list):
                sanitized[key] = [_g2lex_reference_view(ref, assets) for ref in item]
            else:
                sanitized[key] = _strip_profile_paths(item, assets)
        return sanitized
    if isinstance(value, list):
        return [_strip_profile_paths(item, assets) for item in value]
    if isinstance(value, str):
        return redact_server_path_text(value)
    return value


def _g2lex_reference_view(
    reference: object, assets: PronunciationAssetStore
) -> dict[str, object]:
    if isinstance(reference, dict):
        path = reference.get("path")
        sha256 = reference.get("sha256")
    else:
        path = reference
        sha256 = None
    if isinstance(path, str):
        asset_id = assets.asset_id_for_path(Path(path))
        if asset_id is not None:
            asset = assets.get(asset_id)
            return {"asset_id": asset_id, "sha256": asset.sha256}
    return {
        "asset_id": None,
        "sha256": sha256 if isinstance(sha256, str) else None,
        "available": False,
        "reason": "Unmanaged server file path omitted.",
    }


def _speech_profile_response(
    profile: readio_api.SpeechReplacementProfileInspection,
) -> dict[str, object]:
    return {
        "path": str(profile.path),
        "schema": profile.schema,
        "version": profile.version,
        "derive_possessives": profile.derive_possessives,
        "replacements": json_value(profile.replacements),
        "effective_replacements": json_value(profile.effective_replacements),
        "fingerprint": profile.fingerprint,
        "valid": True,
    }


def _ensure_replace_flag(output: Path, replace: bool) -> None:
    if output.exists() and not replace:
        raise OperationConflictError(
            f"Profile already exists: {output}. Set replace=true to overwrite it."
        )


def _readio_call(action: Callable[[], _Result], *, category: str) -> _Result:
    try:
        return action()
    except FileExistsError as error:
        raise OperationConflictError(str(error)) from error
    except (FileNotFoundError, ValueError) as error:
        raise InputValidationError(str(error)) from error
    except Exception as error:
        normalized = normalize_readio_error(error, category=category)
        if normalized is None:
            raise
        raise normalized from error
