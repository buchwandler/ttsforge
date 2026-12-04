from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import readio.api as readio_api

pytest.importorskip("pydantic")

from ttsforge.application import AudiobookRequest, InputOverrides, InputValidationError
from ttsforge.application.events import ApplicationEvent
from ttsforge.application.models import ConversionResultView, ProjectPaths
from ttsforge.server.models import AudiobookRequestModel, DocumentPreflightRequest
from ttsforge.server.worker import run_worker


class FakeCoordinator:
    def __init__(self) -> None:
        self.request: AudiobookRequest | None = None
        self.overrides: InputOverrides | None = None

    def prepare(self, request: AudiobookRequest, overrides: InputOverrides):
        self.request = request
        self.overrides = overrides
        print("preparation diagnostic")
        return SimpleNamespace(
            preparation=SimpleNamespace(
                paths=ProjectPaths.for_root(Path("/books/project.ttsforge"))
            ),
            resolved=SimpleNamespace(request=request),
        )

    def execute(self, prepared, *, on_progress=None) -> ConversionResultView:
        del prepared
        print("execution diagnostic")
        assert on_progress is not None
        on_progress(
            ApplicationEvent(
                stage="render",
                kind="stage.progress",
                current=1,
                total=2,
                details={"chapter_number": 3},
            )
        )
        return ConversionResultView(
            output=Path("/books/book.m4b"),
            workspace=Path("/books/project.ttsforge"),
            workspace_mode="modern",
            executed_stages=("render", "export"),
            reused_stages=("convert",),
        )


def _payload(*, debug: bool = False) -> str:
    request = AudiobookRequestModel(
        source="~/books/book.epub",
        engine="kokoro",
        target="target-a",
        voice="voice-a",
        engine_options={"seed": 42, "extra": {"values": [True, None]}},
    )
    return json.dumps(
        {
            "request": request.model_dump(mode="json"),
            "explicit_fields": ["source", "engine", "voice"],
            "debug": debug,
        }
    )


def test_worker_converts_request_and_keeps_stdout_protocol_only() -> None:
    coordinator = FakeCoordinator()
    protocol = io.StringIO()
    diagnostics = io.StringIO()

    result_code = run_worker(
        _payload(),
        protocol,
        diagnostics,
        service_factory=lambda: SimpleNamespace(conversion=coordinator),
    )
    messages = [json.loads(line) for line in protocol.getvalue().splitlines()]

    assert result_code == 0
    assert [message["type"] for message in messages] == [
        "job.state",
        "job.prepared",
        "job.state",
        "workflow.event",
        "job.result",
    ]
    assert messages[0]["state"] == "preparing"
    assert messages[1]["project"] == "/books/project.ttsforge"
    assert messages[3]["event"]["details"] == {"chapter_number": 3}
    assert messages[4]["result"]["output"] == "/books/book.m4b"
    assert coordinator.request is not None
    assert coordinator.request.source == Path.home() / "books" / "book.epub"
    assert coordinator.request.engine_options["extra"] == {"values": [True, None]}
    assert coordinator.overrides == InputOverrides(
        frozenset({"source", "engine", "voice"})
    )
    assert "preparation diagnostic" in diagnostics.getvalue()
    assert "execution diagnostic" in diagnostics.getvalue()
    assert "diagnostic" not in protocol.getvalue()


def test_worker_emits_structured_application_failures_without_tracebacks() -> None:
    class FailingCoordinator:
        def prepare(self, request, overrides):
            raise InputValidationError("The selected source is not a supported book.")

    protocol = io.StringIO()
    diagnostics = io.StringIO()
    result_code = run_worker(
        _payload(),
        protocol,
        diagnostics,
        service_factory=lambda: SimpleNamespace(conversion=FailingCoordinator()),
    )
    messages = [json.loads(line) for line in protocol.getvalue().splitlines()]

    assert result_code == 1
    assert messages[-1]["type"] == "job.error"
    assert messages[-1]["error"]["type"] == "InputValidationError"
    assert messages[-1]["error"]["message"] == (
        "The selected source is not a supported book."
    )
    assert "Traceback" not in diagnostics.getvalue()


def test_worker_debug_traceback_stays_on_diagnostics_stream() -> None:
    class UnexpectedCoordinator:
        def prepare(self, request, overrides):
            raise RuntimeError("private worker detail")

    protocol = io.StringIO()
    diagnostics = io.StringIO()
    result_code = run_worker(
        _payload(debug=True),
        protocol,
        diagnostics,
        service_factory=lambda: SimpleNamespace(conversion=UnexpectedCoordinator()),
    )
    messages = [json.loads(line) for line in protocol.getvalue().splitlines()]

    assert result_code == 1
    assert messages[-1]["error"]["message"] == "An unexpected error occurred."
    assert "private worker detail" not in protocol.getvalue()
    assert "Traceback" in diagnostics.getvalue()
    assert "private worker detail" in diagnostics.getvalue()


def test_worker_process_reserves_stdout_for_protocol() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "ttsforge.server.worker"],
        input="{}",
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    messages = [json.loads(line) for line in result.stdout.splitlines()]

    assert result.returncode == 1
    assert [message["type"] for message in messages] == ["job.state", "job.error"]
    assert "Conversion worker failed: ValidationError" in result.stderr


class FakeDocumentReadio:
    def __init__(self) -> None:
        self.request: readio_api.RenderRequest | None = None
        self.cancellation: readio_api.CancellationToken | None = None

    def inspect(self, request: readio_api.RenderRequest) -> object:
        self.request = request
        return SimpleNamespace(workspace=request.bundle, output=request.output)

    def render(
        self,
        request: readio_api.RenderRequest,
        *,
        on_progress,
        cancellation: readio_api.CancellationToken,
    ) -> readio_api.RenderResult:
        self.request = request
        self.cancellation = cancellation
        cancellation.raise_if_cancelled()
        on_progress(
            readio_api.WorkflowEvent(
                stage="render",
                kind="stage.progress",
                current=1,
                total=2,
                details={"block": 1},
            )
        )
        assert request.output is not None
        return readio_api.RenderResult(
            output=request.output,
            workspace=request.bundle,
            workspace_mode="persistent" if request.bundle else "temporary",
            variant=request.variant or "cast-a",
            executed_stages=("render", "export"),
            reused_stages=("convert",),
            warnings=(),
        )


def _document_payload(source: Path, profile: Path, output: Path) -> str:
    request = DocumentPreflightRequest(
        source=str(source),
        profile=str(profile),
        language="en-US",
        output=str(output),
        format="mp3",
        variant="cast-a",
    )
    return json.dumps(
        {
            "kind": "document",
            "request": request.model_dump(mode="json"),
            "explicit_fields": [],
            "debug": False,
        }
    )


def test_worker_dispatches_document_render_and_normalizes_progress_result(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.ssmd"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "document.mp3"
    readio = FakeDocumentReadio()
    protocol = io.StringIO()
    diagnostics = io.StringIO()

    result_code = run_worker(
        _document_payload(source, profile, output),
        protocol,
        diagnostics,
        service_factory=lambda: SimpleNamespace(readio=readio),
    )
    messages = [json.loads(line) for line in protocol.getvalue().splitlines()]

    assert result_code == 0
    assert [message["type"] for message in messages] == [
        "job.state",
        "job.prepared",
        "job.state",
        "workflow.event",
        "job.result",
    ]
    assert messages[1]["kind"] == "document"
    assert messages[1]["project"] is None
    assert Path(messages[1]["output"]) == output
    assert messages[3]["event"]["details"] == {"block": 1}
    assert messages[4]["kind"] == "document"
    assert Path(messages[4]["result"]["output"]) == output
    assert readio.request is not None
    assert readio.request.source == source
    assert readio.request.profile == profile
    assert readio.request.language == "en-US"
    assert readio.request.variant == "cast-a"
    assert readio.request.format == "mp3"
    assert "Conversion" not in diagnostics.getvalue()


def test_worker_propagates_cooperative_document_cancellation(tmp_path: Path) -> None:
    source = tmp_path / "document.ssmd"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "document.mp3"
    readio = FakeDocumentReadio()
    cancellation = readio_api.CancellationToken()
    cancellation.cancel()
    protocol = io.StringIO()

    result_code = run_worker(
        _document_payload(source, profile, output),
        protocol,
        io.StringIO(),
        service_factory=lambda: SimpleNamespace(readio=readio),
        cancellation=cancellation,
    )
    messages = [json.loads(line) for line in protocol.getvalue().splitlines()]

    assert result_code == 1
    assert readio.cancellation is cancellation
    assert messages[-1]["type"] == "job.error"
    assert not any(message["type"] == "job.result" for message in messages)
