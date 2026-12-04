"""Document inspection and SSMD voice-requirement routes."""

from __future__ import annotations

import importlib.metadata
import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from fastapi import APIRouter

from ...application.errors import InputValidationError
from ...application.serialization import json_value
from ...readio_backend import ReadioAPI as readio_api
from ...readio_backend import normalize_readio_error
from ..models import (
    DocumentInspectionResponseModel,
    DocumentInspectRequest,
    DocumentPreflightRequest,
    DocumentVoiceRequirementsRequest,
    DocumentVoiceRequirementsResponseModel,
    DocumentWorkflowPlanResponseModel,
)
from ..requests import readio_render_request, request_path

_Result = TypeVar("_Result")


def create_document_router(readio: readio_api.Readio) -> APIRouter:
    router = APIRouter()

    @router.post("/documents/inspect", response_model=DocumentInspectionResponseModel)
    def inspect_document(body: DocumentInspectRequest) -> object:
        path = _readable_source(body.path)
        capabilities = _readio_call(
            lambda: readio.source_capabilities(path),
            category="source inspection failure",
        )
        inspection = capabilities.source
        _require_document(inspection.kind)
        return {
            "source": str(inspection.source),
            "kind": inspection.kind,
            "metadata": json_value(inspection.metadata),
            "chapters": [
                {
                    "number": chapter.number,
                    "title": chapter.title,
                    "source_id": chapter.source_id,
                    "parent_id": chapter.parent_id,
                    "level": chapter.level,
                    "char_count": chapter.char_count,
                }
                for chapter in inspection.chapters
            ],
            "capabilities": {
                "chapter_selection": capabilities.chapter_selection,
                "persistent_workspace": capabilities.persistent_workspace,
                "default_output_format": capabilities.default_output_format,
            },
            "adapters": _document_adapters(),
        }

    @router.post(
        "/documents/voice-requirements",
        response_model=DocumentVoiceRequirementsResponseModel,
    )
    def inspect_voice_requirements(body: DocumentVoiceRequirementsRequest) -> object:
        path = _readable_source(body.path)
        inspection = _readio_call(
            lambda: readio.inspect_source(path),
            category="source inspection failure",
        )
        _require_document(inspection.kind)
        requirements = _readio_call(
            lambda: readio.inspect_document_voice_requirements(path),
            category="document voice-requirement inspection failure",
        )
        return {
            "source": str(requirements.source),
            "roles": [
                {"name": role.name, "blocks": role.blocks}
                for role in requirements.roles
            ],
            "default_role_candidate": requirements.default_role_candidate,
            "uses_default_role": requirements.uses_default_role,
            "implicit_blocks": requirements.implicit_blocks,
        }

    @router.post(
        "/documents/preflight",
        response_model=DocumentWorkflowPlanResponseModel,
    )
    def preflight_document(body: DocumentPreflightRequest) -> object:
        render_request = _readio_call(
            lambda: readio_render_request(body),
            category="document workflow preflight request failure",
        )
        plan = _readio_call(
            lambda: readio.inspect(render_request),
            category="document workflow preflight failure",
        )
        return readio_api.workflow_plan_to_dict(plan)["result"]

    return router


def _readable_source(value: str) -> Path:
    path = request_path(value)
    if not path.is_file() or not os.access(path, os.R_OK):
        raise InputValidationError(f"Source must be a readable file: {path}.")
    return path


def _require_document(kind: str) -> None:
    if kind != "document":
        raise InputValidationError(
            "This source is a book. Use the audiobook workflow through "
            "POST /api/v1/sources/inspect and POST /api/v1/jobs."
        )


def _document_adapters() -> dict[str, object]:
    return {
        "pdf": _adapter_capability("pypdf"),
        "docx": _adapter_capability("python-docx"),
    }


def _adapter_capability(package: str) -> dict[str, object]:
    try:
        version = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return {
            "package": package,
            "available": False,
            "version": None,
            "reason": "Optional document adapter package is not installed.",
        }
    return {
        "package": package,
        "available": True,
        "version": version,
        "reason": None,
    }


def _readio_call(action: Callable[[], _Result], *, category: str) -> _Result:
    try:
        return action()
    except Exception as error:
        normalized = normalize_readio_error(error, category=category)
        if normalized is not None:
            raise normalized from error
        if isinstance(error, (FileNotFoundError, ValueError)):
            raise InputValidationError(str(error)) from error
        raise
