"""Convert validated HTTP/worker request models at the application boundary."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from ..application import (
    AudiobookMetadata,
    AudiobookRequest,
    InputOverrides,
    InputValidationError,
    PronunciationSelection,
)
from ..readio_backend import ReadioAPI as readio_api
from .models import (
    AudiobookRequestModel,
    DocumentPreflightRequest,
    DocumentVoiceProfileCreateRequest,
    PronunciationSelectionModel,
    SpeechInventoryRequestModel,
    SpeechReplacementProfileSaveRequest,
    SpeechSynthesizeRequestModel,
    VoiceProfileCreateRequest,
)


class PronunciationAssetResolver(Protocol):
    def resolve_reference(
        self, asset_id: str, expected_sha256: str | None = None
    ) -> dict[str, object]: ...


_PRONUNCIATION_OPTION_KEYS = frozenset(
    {"lexicons", "g2lex_files", "lexicon_data_policy"}
)


def pronunciation_inputs(
    engine_options: dict[str, object],
    model: PronunciationSelectionModel,
    *,
    assets: PronunciationAssetResolver | None = None,
    allow_managed_paths: bool = False,
) -> tuple[dict[str, object], PronunciationSelection]:
    selection_values = model.model_dump()
    for key in _PRONUNCIATION_OPTION_KEYS.intersection(engine_options):
        if selection_values[key] is not None:
            raise InputValidationError(
                f"Pronunciation field {key!r} was supplied more than once."
            )
        selection_values[key] = engine_options[key]
    try:
        merged_selection = PronunciationSelectionModel.model_validate(selection_values)
    except ValidationError as error:
        raise InputValidationError(str(error)) from error
    clean_options = {
        key: value
        for key, value in engine_options.items()
        if key not in _PRONUNCIATION_OPTION_KEYS
    }
    return clean_options, pronunciation_selection(
        merged_selection,
        assets=assets,
        allow_managed_paths=allow_managed_paths,
    )


def application_request(
    model: AudiobookRequestModel,
    *,
    assets: PronunciationAssetResolver | None = None,
    allow_managed_paths: bool = False,
) -> AudiobookRequest:
    engine_options, pronunciation = pronunciation_inputs(
        model.engine_options,
        model.pronunciation,
        assets=assets,
        allow_managed_paths=allow_managed_paths,
    )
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
        engine_options=engine_options,
        pronunciation=pronunciation,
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
        retention_policy=model.retention_policy,
        new_variant=model.new_variant,
    )


def pronunciation_selection(
    model: PronunciationSelectionModel,
    *,
    assets: PronunciationAssetResolver | None = None,
    allow_managed_paths: bool = False,
) -> PronunciationSelection:
    g2lex_files: tuple[object, ...] | None = None
    if model.g2lex_files is not None:
        resolved: list[object] = []
        for reference in model.g2lex_files:
            if not isinstance(reference, Mapping):
                raise InputValidationError("G2Lex asset reference must be an object.")
            path = reference.get("path")
            sha256 = reference.get("sha256")
            if allow_managed_paths and isinstance(path, str):
                resolved.append(
                    {
                        "asset_id": reference.get("asset_id"),
                        "path": Path(path),
                        "sha256": sha256 if isinstance(sha256, str) else None,
                    }
                )
                continue
            asset_id = reference.get("asset_id")
            if asset_id is not None:
                if not isinstance(asset_id, str) or not isinstance(
                    sha256, (str, type(None))
                ):
                    raise InputValidationError("G2Lex asset reference is invalid.")
                if assets is None:
                    raise InputValidationError("Managed G2Lex assets are unavailable.")
                resolved.append(assets.resolve_reference(asset_id, sha256))
                continue
            raise InputValidationError(
                "G2Lex selections must reference a managed server upload."
            )
        g2lex_files = tuple(resolved)
    return PronunciationSelection(
        lexicons=None if model.lexicons is None else tuple(model.lexicons),
        g2lex_files=g2lex_files,
        lexicon_data_policy=model.lexicon_data_policy,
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
    *,
    assets: PronunciationAssetResolver | None = None,
) -> dict[str, object]:
    options = {role: dict(values) for role, values in model.options.items()}
    reserved = {"lexicons", "g2lex_files", "lexicon_data_policy"}
    for role, role_options in options.items():
        if reserved.intersection(role_options):
            raise InputValidationError(
                f"Pronunciation fields for role {role!r} must use "
                "the pronunciation object."
            )
    for role, selection_model in model.pronunciation.items():
        selection = pronunciation_selection(selection_model, assets=assets)
        role_options = options.setdefault(role, {})
        if selection.lexicons is not None:
            role_options["lexicons"] = selection.lexicons
        if selection.g2lex_files is not None:
            role_options["g2lex_files"] = selection.g2lex_files
        if selection.lexicon_data_policy is not None:
            role_options["lexicon_data_policy"] = selection.lexicon_data_policy
    return {
        "source": request_path(model.source),
        "output": request_path(model.output),
        "engine": model.engine,
        "target": model.target,
        "language": model.language,
        "voices": model.voices,
        "speakers": model.speakers,
        "aliases": model.aliases,
        "options": options,
        "default_role": model.default_role,
        "offline": model.offline,
        "refresh": model.refresh,
        "force": model.replace,
    }


def readio_voice_profile_request(
    model: VoiceProfileCreateRequest,
    *,
    assets: PronunciationAssetResolver | None = None,
) -> dict[str, object]:
    reserved = {"lexicons", "g2lex_files", "lexicon_data_policy"}
    if reserved.intersection(model.options):
        raise InputValidationError(
            "Pronunciation fields must use the pronunciation object."
        )
    selection = pronunciation_selection(model.pronunciation, assets=assets)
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
        "lexicons": selection.lexicons,
        "g2lex_files": selection.g2lex_files,
        "lexicon_data_policy": selection.lexicon_data_policy,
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
    *,
    assets: PronunciationAssetResolver | None = None,
) -> readio_api.SpeakRequest:
    engine_options, selection = pronunciation_inputs(
        dict(model.engine_options), model.pronunciation, assets=assets
    )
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
        engine_options=engine_options,
        offline=model.offline,
        refresh=model.refresh,
        pronunciation=readio_api.PronunciationOptions(
            lexicons=selection.lexicons,
            g2lex_files=selection.g2lex_files,
            lexicon_data_policy=selection.lexicon_data_policy,
        ),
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
