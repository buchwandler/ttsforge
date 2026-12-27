from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ttsforge.application import ApplicationEvent, AudiobookRequest, InputOverrides
from ttsforge.application.models import (
    ConversionResultView,
    SpacyModelView,
    WorkflowArtifactView,
    WorkflowPlanView,
    WorkflowStepView,
)
from ttsforge.worker import application


@dataclass(frozen=True)
class _Inspection:
    kind: str = "book"


@dataclass(frozen=True)
class _Preparation:
    paths: dict[str, object]
    inspection: _Inspection
    request: AudiobookRequest
    origins: dict[str, str]
    reused: bool = False


class _Audiobook:
    def __init__(self, preparation: _Preparation) -> None:
        self.preparation = preparation
        self.prepared: list[AudiobookRequest] = []

    def prepare_setup(
        self,
        request: AudiobookRequest,
        overrides: InputOverrides,
        *,
        interactive: bool,
    ) -> _Preparation:
        assert interactive is False
        self.prepared.append(request)
        return self.preparation


class _Conversion:
    def __init__(
        self,
        prepared: object | None = None,
        *,
        result: object | None = None,
        final_workflow: WorkflowPlanView | None = None,
    ) -> None:
        self.prepared = prepared
        self.result = result
        self.final_workflow = final_workflow
        self.prepare_calls = 0
        self.execute_calls = 0
        self.download_authorized: bool | None = None

    def prepare(
        self,
        request: AudiobookRequest,
        overrides: InputOverrides,
        *,
        preparation: _Preparation,
        on_spacy_model: Any,
    ) -> object:
        self.prepare_calls += 1
        self.download_authorized = on_spacy_model(object())
        assert request is preparation.request
        return self.prepared

    def execute(self, prepared: object, *, on_progress: Any) -> object | None:
        self.execute_calls += 1
        on_progress(
            ApplicationEvent(
                stage="render",
                kind="stage.progress",
                current=1,
                total=2,
                elapsed_seconds=1.0,
            )
        )
        return self.result

    def inspect_completion(self, prepared: object) -> object:
        return SimpleNamespace(workflow=self.final_workflow)


def _write_request(root: Path, **changes: Any) -> tuple[Path, AudiobookRequest]:
    source = root / "book.epub"
    source.write_bytes(b"book")
    request: dict[str, object] = {"source": "book.epub"}
    request.update(changes)
    request_file = root / "request.json"
    request_file.write_text(
        json.dumps({"request": request, "explicit_fields": []}), encoding="utf-8"
    )
    return request_file, AudiobookRequest(source=source, **changes)


def _cancel_event() -> threading.Event:
    return threading.Event()


def test_inspect_state_uses_authoritative_shared_workflow_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    saved = AudiobookRequest(source=project / "book.epub")
    workflow = WorkflowPlanView(
        source=saved.source,
        workspace=project,
        workspace_mode="project",
        output=project / "book.m4b",
        steps=(
            WorkflowStepView(
                stage="render",
                package="voicerender",
                action="reuse",
                selector=None,
                reason="artifact_current",
                state="complete",
            ),
        ),
    )
    audiobook = SimpleNamespace(
        load_saved_setup=lambda _paths: saved,
        status=lambda _paths: workflow,
    )
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, None, None)
    )
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "sha256:runtime"}
    )

    result = application.run_application_method(
        "inspect_state", {"project_root": "project"}, _cancel_event(), lambda *_: None
    )

    state = result["state"]
    assert isinstance(state, dict)
    assert state["state"] == "complete"
    assert state["reusable"] is True
    assert result["authoritative"] is True
    assert result["runtime_fingerprint"] == "sha256:runtime"
    assert str(project) not in json.dumps(result)


def test_inventory_hashes_authoritative_refs_but_gates_portable_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    output = project / "book.m4b"
    output.write_bytes(b"audio")
    saved = AudiobookRequest(source=project / "book.epub")
    workflow = WorkflowPlanView(
        source=saved.source,
        workspace=project,
        workspace_mode="project",
        output=output,
        steps=(
            WorkflowStepView(
                stage="export",
                package="audioexport",
                action="reuse",
                selector=None,
                reason="artifact_current",
                state="complete",
                outputs=(
                    WorkflowArtifactView(
                        kind="audiobook",
                        owner="audioexport",
                        path=output,
                        identity="readio-output-id",
                        state="complete",
                    ),
                ),
            ),
        ),
    )
    audiobook = SimpleNamespace(
        load_saved_setup=lambda _paths: saved,
        status=lambda _paths: workflow,
    )
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, None, None)
    )
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "sha256:runtime"}
    )

    result = application.run_application_method(
        "inventory", {"project_root": "project"}, _cancel_event(), lambda *_: None
    )

    assert result["available"] is True
    assert result["portability"] == "unknown"
    assert result["import_supported"] is False
    manifest = result["manifest"]
    assert isinstance(manifest, dict)
    manifest_hash = manifest["manifest_hash"]
    assert isinstance(manifest_hash, str)
    assert manifest_hash.startswith("sha256:")
    assert str(project) not in json.dumps(result)


def test_inventory_reports_missing_authoritative_refs_without_scanning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    saved = AudiobookRequest(source=project / "book.epub")
    workflow = WorkflowPlanView(
        source=saved.source,
        workspace=project,
        workspace_mode="project",
        output=project / "book.m4b",
        steps=(),
    )
    audiobook = SimpleNamespace(
        load_saved_setup=lambda _paths: saved,
        status=lambda _paths: workflow,
    )
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, None, None)
    )
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "sha256:runtime"}
    )

    result = application.run_application_method(
        "inventory", {"project_root": "project"}, _cancel_event(), lambda *_: None
    )

    assert result["available"] is False
    assert result["import_supported"] is False
    reason = result["reason"]
    assert isinstance(reason, dict)
    assert reason["code"] == "artifact_inventory_unavailable"


def test_resolve_setup_uses_shared_read_only_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, request = _write_request(tmp_path)
    preparation = _Preparation(
        {"root": tmp_path / "project"}, _Inspection(), request, {"engine": "source"}
    )
    audiobook = _Audiobook(preparation)
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, None, object())
    )

    result = application.run_application_method(
        "resolve_setup",
        {"request_file": request_file.name},
        _cancel_event(),
        lambda *_: None,
    )

    serialized_request = result["request"]
    assert isinstance(serialized_request, dict)
    assert serialized_request["source"] == (tmp_path / "book.epub").as_posix()
    assert result["inspection"] == {"kind": "book"}
    assert audiobook.prepared == [request]


def test_request_file_rejects_workspace_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "book.epub"
    source.write_bytes(b"book")
    (tmp_path / "request.json").write_text(
        json.dumps({"request": {"source": "../book.epub"}, "explicit_fields": []}),
        encoding="utf-8",
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application.run_application_method(
            "resolve_setup",
            {"request_file": "request.json"},
            _cancel_event(),
            lambda *_: None,
        )

    assert error.value.code == "unsafe_path"


def test_request_file_rejects_non_finite_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "book.epub").write_bytes(b"book")
    (tmp_path / "request.json").write_text(
        '{"request":{"source":"book.epub","speed":1e400},"explicit_fields":[]}',
        encoding="utf-8",
    )

    with pytest.raises(application.ProtocolError) as error:
        application.run_application_method(
            "resolve_setup",
            {"request_file": "request.json"},
            _cancel_event(),
            lambda *_: None,
        )

    assert error.value.code == "invalid_json"


def test_preflight_requires_setup_mutation_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, _ = _write_request(tmp_path)
    prepare_calls: list[object] = []
    monkeypatch.setattr(
        application, "_prepare", lambda *args, **kwargs: prepare_calls.append(args)
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application.run_application_method(
            "preflight",
            {
                "request_file": request_file.name,
                "allow_setup_mutation": False,
            },
            _cancel_event(),
            lambda *_: None,
        )

    assert error.value.code == "side_effect_authorization_required"
    assert prepare_calls == []


def test_preflight_returns_authorized_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, _ = _write_request(tmp_path)
    report: dict[str, object] = {
        "schema": "ttsforge-worker-preflight",
        "preflight_identity": "sha256:test",
    }
    calls: list[tuple[object, object, bool]] = []

    def prepare(
        request: AudiobookRequest,
        overrides: InputOverrides,
        *,
        allow_model_downloads: bool,
        expected_request_hash: str | None = None,
    ) -> tuple[object, dict[str, object], object]:
        calls.append((request, overrides, allow_model_downloads))
        assert expected_request_hash is None
        return object(), report, object()

    monkeypatch.setattr(application, "_prepare", prepare)
    result = application.run_application_method(
        "preflight",
        {
            "request_file": request_file.name,
            "allow_setup_mutation": True,
            "allow_model_downloads": False,
        },
        _cancel_event(),
        lambda *_: None,
    )

    assert result is report
    assert len(calls) == 1
    assert calls[0][2] is False


def test_render_rejects_changed_runtime_before_setup_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, _ = _write_request(tmp_path)
    prepare_calls: list[object] = []
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "new"}
    )
    monkeypatch.setattr(
        application, "_prepare", lambda *args, **kwargs: prepare_calls.append(args)
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application.run_application_method(
            "render",
            {
                "request_file": request_file.name,
                "allow_setup_mutation": True,
                "preflight_identity": "sha256:identity",
                "preflight_request_hash": "sha256:request",
                "preflight_runtime_fingerprint": "old",
            },
            _cancel_event(),
            lambda *_: None,
        )

    assert error.value.code == "stale_preflight"
    assert prepare_calls == []


def test_render_rechecks_identity_then_emits_verified_progress_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, _ = _write_request(tmp_path)
    output = tmp_path / "out.m4b"
    output.write_bytes(b"audio")
    report: dict[str, object] = {
        "preflight_identity": "sha256:identity",
        "request_hash": "sha256:request",
        "runtime_fingerprint": "sha256:runtime",
    }
    workflow = WorkflowPlanView(
        source=tmp_path / "book.epub",
        workspace=tmp_path,
        workspace_mode="project",
        output=output,
        steps=(
            WorkflowStepView(
                stage="render",
                package="readio",
                action="reuse",
                selector=None,
                reason="artifact_current",
                state="complete",
            ),
        ),
    )
    render_result = ConversionResultView(
        output=output,
        workspace=tmp_path,
        workspace_mode="project",
        executed_stages=("render",),
        reused_stages=(),
    )
    prepared = object()
    conversion = _Conversion(result=render_result, final_workflow=workflow)

    def prepare(
        request: AudiobookRequest,
        overrides: InputOverrides,
        *,
        allow_model_downloads: bool,
        expected_request_hash: str | None = None,
    ) -> tuple[object, dict[str, object], _Conversion]:
        assert expected_request_hash == "sha256:request"
        return prepared, report, conversion

    monkeypatch.setattr(application, "_prepare", prepare)
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "sha256:runtime"}
    )
    emitted: list[tuple[str, dict[str, object]]] = []

    result = application.run_application_method(
        "render",
        {
            "request_file": request_file.name,
            "allow_setup_mutation": True,
            "allow_model_downloads": False,
            "preflight_identity": "sha256:identity",
            "preflight_request_hash": "sha256:request",
            "preflight_runtime_fingerprint": "sha256:runtime",
        },
        _cancel_event(),
        lambda event, data: emitted.append((event, data)),
    )

    result_payload = result["result"]
    workflow_result = result["workflow"]
    output_integrity = result["output_integrity"]
    assert isinstance(result_payload, dict)
    assert isinstance(workflow_result, dict)
    assert isinstance(output_integrity, dict)
    assert result_payload["output"] == "out.m4b"
    assert workflow_result["state"] == "complete"
    assert workflow_result["reusable"] is True
    assert output_integrity["size_bytes"] == 5
    assert output_integrity["sha256"] == (
        "sha256:6ed8919ce20490a5e3ad8630a4fab69475297abd07db73918dd5f36fcfaeb11b"
    )
    assert conversion.execute_calls == 1
    assert emitted == [
        (
            "workflow.progress",
            {
                "stage": "render",
                "kind": "stage.progress",
                "message": None,
                "package": None,
                "selector": None,
                "current": 1,
                "total": 2,
                "elapsed_seconds": 1.0,
                "details": {},
                "eta_seconds": None,
                "eta_confidence": None,
            },
        )
    ]


def test_output_integrity_rejects_empty_file(tmp_path: Path) -> None:
    output = tmp_path / "empty.m4b"
    output.write_bytes(b"")
    result = ConversionResultView(
        output=output,
        workspace=tmp_path,
        workspace_mode="project",
        executed_stages=("render",),
        reused_stages=(),
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application._verify_output(result, tmp_path)

    assert error.value.code == "output_integrity_failed"


def test_render_gates_partial_authoritative_workflow_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    request_file, _ = _write_request(tmp_path)
    output = tmp_path / "out.m4b"
    output.write_bytes(b"partial")
    report: dict[str, object] = {
        "preflight_identity": "sha256:identity",
        "request_hash": "sha256:request",
        "runtime_fingerprint": "sha256:runtime",
    }
    workflow = WorkflowPlanView(
        source=tmp_path / "book.epub",
        workspace=tmp_path,
        workspace_mode="project",
        output=output,
        steps=(
            WorkflowStepView(
                stage="render",
                package="readio",
                action="execute",
                selector=None,
                reason="artifact_partial",
                state="partial",
            ),
        ),
    )
    conversion = _Conversion(
        result=ConversionResultView(
            output=output,
            workspace=tmp_path,
            workspace_mode="project",
            executed_stages=("render",),
            reused_stages=(),
        ),
        final_workflow=workflow,
    )
    monkeypatch.setattr(
        application,
        "_prepare",
        lambda *args, **kwargs: (object(), report, conversion),
    )
    monkeypatch.setattr(
        application, "runtime_status", lambda: {"runtime_fingerprint": "sha256:runtime"}
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application.run_application_method(
            "render",
            {
                "request_file": request_file.name,
                "allow_setup_mutation": True,
                "preflight_identity": "sha256:identity",
                "preflight_request_hash": "sha256:request",
                "preflight_runtime_fingerprint": "sha256:runtime",
            },
            _cancel_event(),
            lambda *_: None,
        )

    assert error.value.code == "unsafe_workflow_state"
    assert conversion.execute_calls == 1


def test_preflight_request_identity_is_checked_before_setup_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = AudiobookRequest(source=tmp_path / "book.epub")
    preparation = _Preparation(
        {"root": tmp_path / "project"}, _Inspection(), request, {}
    )
    audiobook = _Audiobook(preparation)
    conversion = _Conversion()
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, conversion, object())
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application._prepare(
            request,
            InputOverrides(frozenset()),
            allow_model_downloads=False,
            expected_request_hash="sha256:previous-request",
        )

    assert error.value.code == "stale_preflight"
    assert error.value.details["setup_persisted"] is False
    assert conversion.prepare_calls == 0


def test_missing_spacy_model_is_not_provisioned_without_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = AudiobookRequest(source=tmp_path / "book.epub", language="en", spacy="sm")
    preparation = _Preparation(
        {"root": tmp_path / "project"}, _Inspection(), request, {}
    )
    audiobook = _Audiobook(preparation)
    conversion = _Conversion()
    missing = SpacyModelView("en", "sm", "en_core_web_sm", False, None, None)
    catalog = SimpleNamespace(inspect_spacy_model=lambda *_: missing)
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, conversion, catalog)
    )

    with pytest.raises(application.WorkerApplicationError) as error:
        application._prepare(
            request, InputOverrides(frozenset()), allow_model_downloads=False
        )

    assert error.value.code == "model_missing"
    assert error.value.details["setup_persisted"] is False
    assert conversion.prepare_calls == 0


def test_authorized_spacy_model_provisioning_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = AudiobookRequest(source=tmp_path / "book.epub", language="en", spacy="sm")
    preparation = _Preparation(
        {"root": tmp_path / "project"}, _Inspection(), request, {}
    )
    audiobook = _Audiobook(preparation)
    model_before = SpacyModelView("en", "sm", "en_core_web_sm", False, None, None)
    model_after = SpacyModelView("en", "sm", "en_core_web_sm", True, "3.8", "3.8")
    catalog = SimpleNamespace(inspect_spacy_model=lambda *_: model_before)
    workflow = WorkflowPlanView(
        source=request.source,
        workspace=None,
        workspace_mode="project",
        output=tmp_path / "out.m4b",
        steps=(),
    )
    prepared = SimpleNamespace(
        preflight=SimpleNamespace(workflow=workflow),
        resolved=SimpleNamespace(request=request),
        spacy_model=model_after,
    )
    conversion = _Conversion(prepared)
    monkeypatch.setattr(
        application, "_create_services", lambda: (audiobook, conversion, catalog)
    )
    monkeypatch.setattr(
        application,
        "runtime_status",
        lambda: {
            "runtime_fingerprint": "sha256:runtime",
            "python": {},
            "platform": {},
            "tools": {},
            "claims": {"hardware_support_certified": False},
        },
    )

    _, report, _ = application._prepare(
        request, InputOverrides(frozenset()), allow_model_downloads=True
    )

    assert conversion.prepare_calls == 1
    assert conversion.download_authorized is True
    side_effects = report["side_effects"]
    runtime_needs = report["runtime_needs"]
    assert isinstance(side_effects, dict)
    assert isinstance(runtime_needs, dict)
    assert side_effects == {
        "setup_persisted": True,
        "model_downloads_authorized": True,
        "model_downloaded": True,
    }
    assert runtime_needs["workflow_packages"] == []
