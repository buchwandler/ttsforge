"""Worker method adapters over the shared TTSForge application services."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import fields
from pathlib import Path
from typing import Any, cast

from ..application import (
    ApplicationError,
    AudiobookMetadata,
    AudiobookRequest,
    InputOverrides,
    InputValidationError,
    ProjectPaths,
    json_value,
)
from ..application.catalog_service import CatalogApplicationService
from ..application.conversion import ConversionCoordinator, PreparedConversion
from ..application.models import (
    ConversionResultView,
    SetupPreparation,
    WorkflowPlanView,
)
from ..application.narrations import NarrationApplicationService
from ..application.service import AudiobookApplicationService
from ..readio_backend import ReadioBackend, create_readio
from ..runtime import runtime_status
from .artifacts import (
    ArtifactManifestError,
    build_artifact_manifest,
    verify_artifact_manifest,
)
from .paths import resolve_workspace_path
from .protocol import JsonObject, ProtocolError

_MAX_REQUEST_FILE_BYTES = 1_048_576
_TRANSPORT_FIELDS = {"job_id", "attempt_id"}
_REQUEST_FIELDS = {item.name for item in fields(AudiobookRequest)}
_METADATA_FIELDS = {item.name for item in fields(AudiobookMetadata)}


class WorkerApplicationError(ApplicationError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        category: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.category = category
        self.details = dict(details or {})
        super().__init__(message)


def run_application_method(
    method: str,
    params: JsonObject,
    cancellation: Any,
    emit: Callable[[str, JsonObject], None],
) -> JsonObject:
    """Run one bounded worker method through application-level services."""
    workspace = Path.cwd().resolve()
    if cancellation.is_set():
        raise _cancelled_error()

    if method == "inspect_source":
        _validate_params(params, {"source_file"})
        source = _workspace_path(workspace, _required_string(params, "source_file"))
        audiobook, _, _ = _create_services()
        return {
            "schema": "ttsforge-worker-source-inspection",
            "version": 1,
            "inspection": _json_object(audiobook.inspect_book(source)),
        }

    if method == "resolve_setup":
        _validate_params(params, {"request_file"})
        request, overrides = _read_request_bundle(params, workspace)
        audiobook, _, catalog = _create_services()
        preparation = _prepare_setup(audiobook, catalog, request, overrides)
        return {
            "schema": "ttsforge-worker-resolved-setup",
            "version": 1,
            "paths": _json_object(preparation.paths),
            "inspection": _json_object(preparation.inspection),
            "request": _json_object(preparation.request),
            "origins": _json_object(preparation.origins),
            "reused": preparation.reused,
        }

    if method in {"inspect_state", "inventory"}:
        _validate_params(params, {"project_root"})
        project_root = _workspace_path(
            workspace, _required_string(params, "project_root")
        )
        audiobook, _, _ = _create_services()
        paths = ProjectPaths.for_root(project_root)
        saved = audiobook.load_saved_setup(paths)
        if saved is None:
            raise WorkerApplicationError(
                "project has no saved audiobook setup",
                code="setup_not_found",
                category="project",
            )
        workflow = audiobook.status(paths)
        state = _workflow_state(workflow)
        request_hash = _identity_hash(_json_object(saved))
        runtime_fingerprint = _runtime_fingerprint()
        if method == "inspect_state":
            return {
                "schema": "ttsforge-worker-state",
                "version": 1,
                "authoritative": True,
                "request_hash": request_hash,
                "runtime_fingerprint": runtime_fingerprint,
                "state": state,
                "workflow": _workflow_payload(workflow),
            }
        try:
            manifest = build_artifact_manifest(
                workflow,
                workspace,
                request_hash=request_hash,
                runtime_fingerprint=runtime_fingerprint,
                workflow_state=state,
            )
            verification = verify_artifact_manifest(
                manifest,
                workspace,
                request_hash=request_hash,
                runtime_fingerprint=runtime_fingerprint,
            )
        except ArtifactManifestError as error:
            return {
                "schema": "ttsforge-worker-artifact-inventory",
                "version": 1,
                "available": False,
                "request_hash": request_hash,
                "runtime_fingerprint": runtime_fingerprint,
                "portability": "unknown",
                "import_supported": False,
                "reason": {"code": error.code, "message": error.message},
            }
        return {
            "schema": "ttsforge-worker-artifact-inventory",
            "version": 1,
            "available": True,
            "manifest": manifest,
            "verification": verification,
            "portability": "unknown",
            "import_supported": False,
            "reason": (
                "Readio owns workflow reuse, but its public artifact references do not "
                "certify relocation."
            ),
        }

    if method in {"preflight", "render"}:
        allowed = {"request_file", "allow_setup_mutation", "allow_model_downloads"}
        if method == "render":
            allowed.update(
                {
                    "preflight_identity",
                    "preflight_request_hash",
                    "preflight_runtime_fingerprint",
                }
            )
        _validate_params(params, allowed)
        request, overrides = _read_request_bundle(params, workspace)
        allow_setup_mutation = _required_boolean(params, "allow_setup_mutation")
        allow_model_downloads = _optional_boolean(
            params, "allow_model_downloads", False
        )
        if not allow_setup_mutation:
            raise WorkerApplicationError(
                "preflight and render require explicit authorization to persist setup",
                code="side_effect_authorization_required",
                category="policy",
                details={"setup_persisted": False},
            )
        expected_request_hash = None
        if method == "render":
            _required_string(params, "preflight_identity")
            expected_request_hash = _required_string(params, "preflight_request_hash")
            expected_runtime = _required_string(params, "preflight_runtime_fingerprint")
            current_runtime = _runtime_fingerprint()
            if current_runtime != expected_runtime:
                raise WorkerApplicationError(
                    "runtime changed after preflight",
                    code="stale_preflight",
                    category="preflight",
                    details={
                        "expected_runtime_fingerprint": expected_runtime,
                        "current_runtime_fingerprint": current_runtime,
                        "setup_persisted": False,
                    },
                )
        prepared, report, conversion = _prepare(
            request,
            overrides,
            allow_model_downloads=allow_model_downloads,
            expected_request_hash=expected_request_hash,
        )
        if method == "preflight":
            return report

        identity_value = params.get("preflight_identity")
        if (
            not isinstance(identity_value, str)
            or identity_value != report["preflight_identity"]
        ):
            raise WorkerApplicationError(
                "request, runtime or workflow state changed after preflight",
                code="stale_preflight",
                category="preflight",
                details={
                    "expected_identity": identity_value,
                    "current_identity": report["preflight_identity"],
                },
            )
        current_fingerprint = _runtime_fingerprint()
        if current_fingerprint != report["runtime_fingerprint"]:
            raise WorkerApplicationError(
                "runtime changed after preflight",
                code="stale_preflight",
                category="preflight",
                details={
                    "expected_runtime_fingerprint": report["runtime_fingerprint"],
                    "current_runtime_fingerprint": current_fingerprint,
                },
            )
        if cancellation.is_set():
            raise _cancelled_error()

        result = conversion.execute(
            prepared,
            on_progress=lambda event: emit("workflow.progress", _progress_event(event)),
        )
        completion = _verify_workflow_completion(
            conversion.inspect_completion(prepared).workflow
        )
        output_integrity = _verify_output(result, workspace)
        result_payload = _json_object(result)
        result_payload["output"] = output_integrity["path"]
        result_payload["workspace"] = output_integrity["workspace"]
        return {
            "schema": "ttsforge-worker-render-result",
            "version": 1,
            "result": result_payload,
            "workflow": completion,
            "output_integrity": output_integrity,
            "preflight_identity": report["preflight_identity"],
        }

    raise WorkerApplicationError(
        f"worker application method {method!r} is not supported",
        code="method_not_found",
        category="protocol",
    )


def _create_services() -> tuple[
    AudiobookApplicationService, ConversionCoordinator, CatalogApplicationService
]:
    backend = ReadioBackend(create_readio())
    audiobook = AudiobookApplicationService(backend)
    catalog = CatalogApplicationService(backend)
    return audiobook, ConversionCoordinator(audiobook, catalog), catalog


def _prepare_setup(
    audiobook: AudiobookApplicationService,
    catalog: CatalogApplicationService,
    request: AudiobookRequest,
    overrides: InputOverrides,
) -> SetupPreparation:
    if request.new_variant:
        return NarrationApplicationService(audiobook, catalog).prepare_setup(
            request, overrides, interactive=False
        )
    return audiobook.prepare_setup(request, overrides, interactive=False)


def _prepare(
    request: AudiobookRequest,
    overrides: InputOverrides,
    *,
    allow_model_downloads: bool,
    expected_request_hash: str | None = None,
) -> tuple[PreparedConversion, JsonObject, ConversionCoordinator]:
    audiobook, conversion, catalog = _create_services()
    preparation = _prepare_setup(audiobook, catalog, request, overrides)
    selected = preparation.request
    if expected_request_hash is not None:
        current_request_hash = _identity_hash(_json_object(selected))
        if current_request_hash != expected_request_hash:
            raise WorkerApplicationError(
                "request changed after preflight",
                code="stale_preflight",
                category="preflight",
                details={
                    "expected_request_hash": expected_request_hash,
                    "current_request_hash": current_request_hash,
                    "setup_persisted": False,
                },
            )
    model_before = None
    if selected.spacy in {"sm", "md", "lg", "trf"}:
        if selected.language is None:
            raise InputValidationError("Language is required to resolve a spaCy model.")
        model_before = catalog.inspect_spacy_model(selected.language, selected.spacy)
        if not model_before.installed and not allow_model_downloads:
            raise WorkerApplicationError(
                f"spaCy model {model_before.model!r} is missing; "
                "model downloads were not authorized",
                code="model_missing",
                category="policy",
                details={
                    "model": model_before.model,
                    "setup_persisted": False,
                    "model_downloads_authorized": False,
                },
            )
        if not model_before.installed and selected.offline:
            raise WorkerApplicationError(
                f"spaCy model {model_before.model!r} is missing in offline mode",
                code="model_missing",
                category="runtime",
                details={"model": model_before.model, "setup_persisted": False},
            )

    try:
        prepared = conversion.prepare(
            selected,
            overrides,
            preparation=preparation,
            on_spacy_model=lambda _: allow_model_downloads,
        )
    except ApplicationError as error:
        details = dict(getattr(error, "details", {}))
        details.update(
            {
                "setup_persistence": "may_have_completed",
                "model_downloads_authorized": allow_model_downloads,
            }
        )
        raise WorkerApplicationError(
            str(error),
            code=getattr(error, "code", None) or "preflight_failed",
            category=getattr(error, "category", None) or "preflight",
            details=details,
        ) from error

    runtime_inventory = runtime_status()
    runtime_fingerprint = runtime_inventory["runtime_fingerprint"]
    workflow = _json_object(prepared.preflight.workflow)
    runtime_needs: JsonObject = {
        "workflow_packages": sorted(
            {step.package for step in prepared.preflight.workflow.steps}
        ),
        "observed": {
            "python": runtime_inventory["python"],
            "platform": runtime_inventory["platform"],
            "tools": runtime_inventory["tools"],
            "claims": runtime_inventory["claims"],
        },
    }
    resolved_request = _json_object(prepared.resolved.request)
    request_hash = _identity_hash(_json_object(selected))
    identity = _identity_hash(
        {
            "request": resolved_request,
            "runtime_fingerprint": runtime_fingerprint,
            "workflow": workflow,
            "policy": {
                "setup_mutation_authorized": True,
                "model_downloads_authorized": allow_model_downloads,
            },
        }
    )
    model_downloaded = (
        model_before is not None
        and not model_before.installed
        and prepared.spacy_model is not None
        and prepared.spacy_model.installed
    )
    report: JsonObject = {
        "schema": "ttsforge-worker-preflight",
        "version": 1,
        "preflight_identity": identity,
        "request_hash": request_hash,
        "runtime_fingerprint": runtime_fingerprint,
        "workflow": workflow,
        "runtime_needs": runtime_needs,
        "warnings": list(prepared.preflight.workflow.warnings),
        "spacy_model": (
            _json_object(prepared.spacy_model)
            if prepared.spacy_model is not None
            else None
        ),
        "side_effects": {
            "setup_persisted": True,
            "model_downloads_authorized": allow_model_downloads,
            "model_downloaded": model_downloaded,
        },
    }
    return prepared, report, conversion


def _progress_event(event: object) -> JsonObject:
    data = _json_object(event)
    data["eta_seconds"] = None
    data["eta_confidence"] = None
    return data


def _runtime_fingerprint() -> str:
    fingerprint = runtime_status().get("runtime_fingerprint")
    if not isinstance(fingerprint, str):
        raise WorkerApplicationError(
            "runtime fingerprint is unavailable",
            code="runtime_incompatible",
            category="runtime",
        )
    return fingerprint


def _workflow_payload(workflow: WorkflowPlanView) -> JsonObject:
    return {
        "executable": workflow.executable,
        "variant": workflow.variant,
        "steps": [
            {
                "stage": step.stage,
                "package": step.package,
                "action": step.action,
                "selector": step.selector,
                "reason_code": step.reason_code,
                "state": step.state,
                "force": step.force,
                "inputs": [
                    {
                        "kind": artifact.kind,
                        "owner": artifact.owner,
                        "state": artifact.state,
                    }
                    for artifact in step.inputs
                ],
                "outputs": [
                    {
                        "kind": artifact.kind,
                        "owner": artifact.owner,
                        "state": artifact.state,
                    }
                    for artifact in step.outputs
                ],
                "blockers": [
                    {
                        "code": blocker.code,
                        "owner": blocker.owner,
                        "recoverable": blocker.recoverable,
                    }
                    for blocker in step.blockers
                ],
            }
            for step in workflow.steps
        ],
    }


def _workflow_state(workflow: WorkflowPlanView) -> JsonObject:
    states = {step.state for step in workflow.steps}
    reusable = (
        bool(workflow.steps)
        and workflow.executable
        and all(
            step.action == "reuse" and step.state == "complete"
            for step in workflow.steps
        )
    )
    if reusable:
        state = "complete"
    elif not workflow.executable or states.intersection({"blocked", "error"}):
        state = "blocked"
    elif "partial" in states:
        state = "partial"
    elif "stale" in states:
        state = "stale"
    else:
        state = "incomplete"
    return {
        "state": state,
        "reusable": reusable,
        "step_count": len(workflow.steps),
        "variant": workflow.variant,
    }


def _verify_workflow_completion(workflow: WorkflowPlanView) -> JsonObject:
    unfinished = [
        {
            "stage": step.stage,
            "package": step.package,
            "action": step.action,
            "state": step.state,
            "reason_code": step.reason_code,
        }
        for step in workflow.steps
        if step.action != "reuse" or step.state != "complete"
    ]
    if not workflow.executable or not workflow.steps or unfinished:
        raise WorkerApplicationError(
            "Readio did not report every workflow stage complete and reusable",
            code="unsafe_workflow_state",
            category="workflow",
            details={
                "executable": workflow.executable,
                "unfinished_steps": unfinished,
            },
        )
    return {
        "state": "complete",
        "reusable": True,
        "step_count": len(workflow.steps),
        "variant": workflow.variant,
    }


def _verify_output(result: ConversionResultView, workspace_root: Path) -> JsonObject:
    if result.workspace is None:
        raise WorkerApplicationError(
            "Readio did not return a workspace for output verification",
            code="output_integrity_failed",
            category="artifact",
        )
    try:
        root = workspace_root.resolve(strict=True)
        project = result.workspace.resolve(strict=True)
        output = result.output
        before = output.lstat()
        resolved_output = output.resolve(strict=True)
        relative_output = resolved_output.relative_to(root)
        relative_project = project.relative_to(root)
    except (OSError, RuntimeError, ValueError) as error:
        raise WorkerApplicationError(
            "render output or workspace is unavailable inside the worker workspace",
            code="output_integrity_failed",
            category="artifact",
        ) from error
    if not project.is_dir():
        raise WorkerApplicationError(
            "Readio workspace is not a directory inside the worker workspace",
            code="output_integrity_failed",
            category="artifact",
        )
    if output.is_symlink() or not stat.S_ISREG(before.st_mode) or before.st_size <= 0:
        raise WorkerApplicationError(
            "render output must be a non-empty regular file",
            code="output_integrity_failed",
            category="artifact",
            details={"path": relative_output.as_posix()},
        )

    digest = hashlib.sha256()
    bytes_hashed = 0
    try:
        with output.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (
                opened.st_dev,
                opened.st_ino,
                opened.st_size,
                opened.st_mtime_ns,
            ) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                raise OSError("render output changed before hashing")
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                bytes_hashed += len(chunk)
            after = os.fstat(stream.fileno())
    except OSError as error:
        raise WorkerApplicationError(
            "render output could not be read for integrity verification",
            code="output_integrity_failed",
            category="artifact",
            details={"path": relative_output.as_posix()},
        ) from error
    if bytes_hashed != before.st_size or (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
        raise WorkerApplicationError(
            "render output changed while its checksum was calculated",
            code="output_integrity_failed",
            category="artifact",
            details={"path": relative_output.as_posix()},
        )
    return {
        "stable_read": True,
        "path": relative_output.as_posix(),
        "workspace": relative_project.as_posix(),
        "size_bytes": bytes_hashed,
        "sha256": f"sha256:{digest.hexdigest()}",
    }


def _read_request_bundle(
    params: JsonObject, workspace: Path
) -> tuple[AudiobookRequest, InputOverrides]:

    request_file = _workspace_path(workspace, _required_string(params, "request_file"))
    if not request_file.is_file():
        raise WorkerApplicationError(
            "request_file must refer to a regular file",
            code="invalid_request",
            category="request",
        )
    if request_file.stat().st_size > _MAX_REQUEST_FILE_BYTES:
        raise WorkerApplicationError(
            "request file exceeds the 1 MiB limit",
            code="request_file_too_large",
            category="request",
        )
    try:
        content = request_file.read_text(encoding="utf-8")
        value = json.loads(
            content,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
        )
    except ProtocolError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise WorkerApplicationError(
            "request file is not valid UTF-8 JSON",
            code="invalid_request_file",
            category="request",
        ) from error
    bundle = _object(value, "request file")
    if set(bundle) != {"request", "explicit_fields"}:
        raise WorkerApplicationError(
            "request file must contain only request and explicit_fields",
            code="invalid_request_file",
            category="request",
        )
    raw_request = _object(bundle["request"], "request")
    explicit = bundle["explicit_fields"]
    if not isinstance(explicit, list) or any(
        not isinstance(item, str) for item in explicit
    ):
        raise WorkerApplicationError(
            "explicit_fields must be an array of strings",
            code="invalid_request_file",
            category="request",
        )
    if len(set(explicit)) != len(explicit):
        raise WorkerApplicationError(
            "explicit_fields must not contain duplicates",
            code="invalid_request_file",
            category="request",
        )
    unknown = set(explicit).difference(_REQUEST_FIELDS)
    if unknown:
        raise WorkerApplicationError(
            "explicit_fields contains unknown request fields",
            code="invalid_request_file",
            category="request",
            details={"fields": sorted(unknown)},
        )
    return _request_from_mapping(raw_request, workspace), InputOverrides(
        frozenset(explicit)
    )


def _request_from_mapping(data: JsonObject, workspace: Path) -> AudiobookRequest:
    unknown = set(data).difference(_REQUEST_FIELDS)
    if unknown:
        raise WorkerApplicationError(
            "request contains unknown fields",
            code="invalid_request_file",
            category="request",
            details={"fields": sorted(unknown)},
        )
    metadata = _metadata(data.get("metadata", {}), workspace)
    return AudiobookRequest(
        source=_workspace_path(workspace, _required_string(data, "source")),
        project=_optional_workspace_path(
            workspace, data.get("project"), must_exist=False
        ),
        chapters=_optional_string(data, "chapters"),
        output=_optional_workspace_path(
            workspace, data.get("output"), must_exist=False
        ),
        language=_optional_string(data, "language"),
        engine=_optional_string(data, "engine"),
        target=_optional_string(data, "target"),
        voice=_optional_string(data, "voice"),
        engine_options=_mapping(data, "engine_options"),
        speed=_optional_number(data, "speed"),
        spacy=_optional_string(data, "spacy"),
        speech_profile=_optional_workspace_path(
            workspace, data.get("speech_profile"), must_exist=True
        ),
        pause_timing=_optional_string(data, "pause_timing"),
        bitrate=_optional_bitrate(data),
        target_lufs=_optional_number(data, "target_lufs"),
        metadata=metadata,
        title=_optional_string(data, "title"),
        author=_optional_string(data, "author"),
        cover=_optional_workspace_path(workspace, data.get("cover"), must_exist=True),
        offline=_optional_boolean(data, "offline", False),
        refresh=_optional_boolean(data, "refresh", False),
        rebuild_from=_optional_string(data, "rebuild_from"),
        replace_output=_optional_boolean(data, "replace_output", False),
        fresh=_optional_boolean(data, "fresh", False),
        new_variant=_optional_boolean(data, "new_variant", False),
    )


def _metadata(value: object, workspace: Path) -> AudiobookMetadata:
    data = _object(value, "metadata")
    unknown = set(data).difference(_METADATA_FIELDS)
    if unknown:
        raise WorkerApplicationError(
            "metadata contains unknown fields",
            code="invalid_request_file",
            category="request",
            details={"fields": sorted(unknown)},
        )
    return AudiobookMetadata(
        title=_optional_string(data, "title"),
        subtitle=_optional_string(data, "subtitle"),
        author=_optional_string(data, "author"),
        narrator=_optional_string(data, "narrator"),
        series=_optional_string(data, "series"),
        series_number=_optional_string(data, "series_number"),
        language=_optional_string(data, "language"),
        publisher=_optional_string(data, "publisher"),
        year=_optional_string(data, "year"),
        cover=_optional_workspace_path(workspace, data.get("cover"), must_exist=True),
    )


def _validate_params(params: JsonObject, allowed: set[str]) -> None:
    unknown = set(params).difference(allowed | _TRANSPORT_FIELDS)
    if unknown:
        raise WorkerApplicationError(
            "worker method contains unknown parameters",
            code="invalid_request",
            category="request",
            details={"fields": sorted(unknown)},
        )


def _workspace_path(workspace: Path, value: str, *, must_exist: bool = True) -> Path:
    try:
        return resolve_workspace_path(workspace, value, must_exist=must_exist)
    except ProtocolError as error:
        raise WorkerApplicationError(
            error.message,
            code=error.code,
            category="path",
        ) from error


def _optional_workspace_path(
    workspace: Path, value: object, *, must_exist: bool
) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise WorkerApplicationError(
            "path fields must be strings or null",
            code="invalid_request_file",
            category="request",
        )
    return _workspace_path(workspace, value, must_exist=must_exist)


def _required_string(data: Mapping[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value:
        raise WorkerApplicationError(
            f"{name} must be a non-empty string",
            code="invalid_request",
            category="request",
        )
    return value


def _optional_string(data: Mapping[str, object], name: str) -> str | None:
    value = data.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise WorkerApplicationError(
            f"{name} must be a string or null",
            code="invalid_request_file",
            category="request",
        )
    return value


def _optional_boolean(data: Mapping[str, object], name: str, default: bool) -> bool:
    value = data.get(name, default)
    if type(value) is not bool:
        raise WorkerApplicationError(
            f"{name} must be boolean",
            code="invalid_request",
            category="request",
        )
    return value


def _required_boolean(data: Mapping[str, object], name: str) -> bool:
    if name not in data:
        raise WorkerApplicationError(
            f"{name} authorization must be explicit",
            code="side_effect_authorization_required",
            category="policy",
        )
    return _optional_boolean(data, name, False)


def _optional_number(data: Mapping[str, object], name: str) -> float | None:
    value = data.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkerApplicationError(
            f"{name} must be a number or null",
            code="invalid_request_file",
            category="request",
        )
    try:
        number = float(value)
    except OverflowError as error:
        raise WorkerApplicationError(
            f"{name} must be a finite number",
            code="invalid_request_file",
            category="request",
        ) from error
    if not math.isfinite(number):
        raise WorkerApplicationError(
            f"{name} must be a finite number",
            code="invalid_request_file",
            category="request",
        )
    return number


def _optional_bitrate(data: Mapping[str, object]) -> str | int | None:
    value = data.get("bitrate")
    if value is None or isinstance(value, str):
        return value
    if type(value) is int:
        return value
    raise WorkerApplicationError(
        "bitrate must be an integer, string or null",
        code="invalid_request_file",
        category="request",
    )


def _mapping(data: Mapping[str, object], name: str) -> dict[str, object]:
    value = data.get(name, {})
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise WorkerApplicationError(
            f"{name} must be a JSON object",
            code="invalid_request_file",
            category="request",
        )
    return value


def _object(value: object, field: str) -> JsonObject:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise WorkerApplicationError(
            f"{field} must be a JSON object",
            code="invalid_request_file",
            category="request",
        )
    return value


def _identity_hash(value: JsonObject) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def _json_object(value: object) -> JsonObject:
    result = json_value(value)
    if not isinstance(result, dict):
        raise TypeError("application result must serialize to a JSON object")
    return cast(JsonObject, result)


def _unique_object(pairs: list[tuple[str, object]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(
                "duplicate_json_field", "request contains a duplicate field"
            )
        result[key] = value
    return result


def _parse_finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ProtocolError("invalid_json", "JSON numbers must be finite")
    return number


def _reject_constant(value: str) -> object:
    raise ProtocolError("invalid_json", f"JSON constant {value} is not permitted")


def _cancelled_error() -> WorkerApplicationError:
    return WorkerApplicationError(
        "worker method was cancelled",
        code="cancelled",
        category="cancellation",
    )
