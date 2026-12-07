"""Convert validated HTTP/worker request models at the application boundary."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from ..application import (
    AudiobookMetadata,
    AudiobookRequest,
    InputOverrides,
    InputValidationError,
)
from ..readio_backend import ReadioAPI as readio_api
from .models import (
    AudiobookRequestModel,
    DocumentPreflightRequest,
    DocumentVoiceProfileCreateRequest,
    SpeechInventoryRequestModel,
    SpeechReplacementProfileSaveRequest,
    SpeechSynthesizeRequestModel,
    VoiceProfileCreateRequest,
)


def application_request(model: AudiobookRequestModel) -> AudiobookRequest:
    metadata_values = model.metadata.model_dump()
    metadata_values["cover"] = _path(model.metadata.cover)
    metadata = AudiobookMetadata(**metadata_values)
    return AudiobookRequest(
        source=request_path(model.source),
        project=_path(model.project),
        chapters=model.chapters,
        output=_path(model.output),
        language=model.language,
        engine=model.engine,
        target=model.target,
        voice=model.voice,
        engine_options=model.engine_options,
        speed=model.speed,
        spacy=model.spacy,
        speech_profile=_path(model.speech_profile),
        pause_timing=model.pause_timing,
        bitrate=model.bitrate,
        target_lufs=model.target_lufs,
        metadata=metadata,
        title=model.title,
        author=model.author,
        cover=_path(model.cover),
        offline=model.offline,
        refresh=model.refresh,
        rebuild_from=model.rebuild_from,
        replace_output=model.replace_output,
        fresh=model.fresh,
        new_variant=model.new_variant,
    )


def readio_render_request(model: DocumentPreflightRequest) -> readio_api.RenderRequest:
    return readio_api.RenderRequest(
        source=request_path(model.source),
        profile=request_path(model.profile),
        language=model.language,
        bundle=_path(model.bundle),
        variant=model.variant,
        output=_path(model.output),
        format=model.format,
        bitrate=model.bitrate,
        sample_rate=model.sample_rate,
        channels=model.channels,
        rebuild_from=model.rebuild_from,
        replace_output=model.replace_output,
    )


def readio_document_profile_request(
    model: DocumentVoiceProfileCreateRequest,
) -> dict[str, object]:
    return {
        "source": request_path(model.source),
        "output": request_path(model.output),
        "engine": model.engine,
        "target": model.target,
        "language": model.language,
        "voices": model.voices,
        "speakers": model.speakers,
        "aliases": model.aliases,
        "options": model.options,
        "default_role": model.default_role,
        "offline": model.offline,
        "refresh": model.refresh,
        "force": model.replace,
    }


def readio_voice_profile_request(model: VoiceProfileCreateRequest) -> dict[str, object]:
    voice_source = model.voice_source
    if isinstance(voice_source, str):
        voice_source = request_path(voice_source)
    return {
        "engine": model.engine,
        "target": model.target,
        "language": model.language,
        "output": request_path(model.output),
        "role": model.role,
        "voice": model.voice,
        "voicefolio_ref": model.voicefolio_ref,
        "reference_wav": _path(model.reference_wav),
        "prepared_voice": _path(model.prepared_voice),
        "voice_source": voice_source,
        "speaker": model.speaker,
        "options": model.options,
        "offline": model.offline,
        "refresh": model.refresh,
        "force": model.replace,
    }


def readio_speech_replacement_request(
    model: SpeechReplacementProfileSaveRequest,
) -> readio_api.SpeechReplacementProfileWriteRequest:
    return readio_api.SpeechReplacementProfileWriteRequest(
        path=request_path(model.path),
        replacements=model.replacements,
        derive_possessives=model.derive_possessives,
        replace=model.replace,
    )


def readio_speech_inventory_request(
    model: SpeechInventoryRequestModel,
) -> readio_api.SpeechInventoryRequest:
    return readio_api.SpeechInventoryRequest(
        source=request_path(model.source),
        speech_profile=_path(model.speech_profile),
        chapters=model.chapters,
        language=model.language,
        spacy=model.spacy,
        include_existing=model.include_existing,
        max_contexts=model.max_contexts,
    )


def readio_speak_request(
    model: SpeechSynthesizeRequestModel,
) -> readio_api.SpeakRequest:
    return readio_api.SpeakRequest(
        text=model.text,
        profile=_path(model.profile),
        role=model.role,
        engine=model.engine,
        target=model.target,
        voice=model.voice,
        speaker=model.speaker,
        language=model.language,
        spacy_model_size=model.spacy_model_size,
        engine_options=model.engine_options,
        offline=model.offline,
        refresh=model.refresh,
    )


def application_overrides(explicit_fields: list[str]) -> InputOverrides:
    valid_fields = {item.name for item in fields(AudiobookRequest)}
    unknown = sorted(set(explicit_fields) - valid_fields)
    if unknown:
        raise InputValidationError(
            "Unknown explicit request fields: " + ", ".join(unknown)
        )
    if len(set(explicit_fields)) != len(explicit_fields):
        raise InputValidationError("Explicit request fields must be unique.")
    return InputOverrides(frozenset(explicit_fields))


def request_path(value: str) -> Path:
    return Path(value).expanduser()


def _path(value: str | None) -> Path | None:
    return request_path(value) if value is not None else None
