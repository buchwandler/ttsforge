"""Isolated JSONL conversion worker process."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import traceback
from collections.abc import Callable
from contextlib import redirect_stdout
from typing import Protocol, TextIO

from ..application import (
    AudiobookRequest,
    InputOverrides,
    InputValidationError,
    error_view,
    json_value,
)
from ..application.conversion import PreparedConversion
from ..application.events import ApplicationEvent
from ..application.models import ConversionResultView
from ..readio_backend import ReadioAPI as readio_api
from ..readio_backend import normalize_readio_error
from .models import DocumentPreflightRequest, JobSubmissionModel
from .requests import (
    application_overrides,
    application_request,
    readio_render_request,
)


class ConversionRunner(Protocol):
    def prepare(
        self, request: AudiobookRequest, overrides: InputOverrides
    ) -> PreparedConversion: ...

    def execute(
        self,
        prepared: PreparedConversion,
        *,
        on_progress: Callable[[ApplicationEvent], None] | None = None,
    ) -> ConversionResultView: ...


class WorkerServices(Protocol):
    @property
    def conversion(self) -> ConversionRunner: ...
    @property
    def readio(self) -> readio_api.Readio: ...


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    cancellation = readio_api.CancellationToken()

    def cancel_worker(_signum: int, _frame: object) -> None:
        cancellation.cancel()

    signal.signal(signal.SIGTERM, cancel_worker)
    signal.signal(signal.SIGINT, cancel_worker)
    stdout_fd = sys.stdout.fileno()
    protocol_fd = os.dup(stdout_fd)
    os.dup2(sys.stderr.fileno(), stdout_fd)
    with os.fdopen(protocol_fd, "w", encoding="utf-8", buffering=1) as protocol:
        return run_worker(
            sys.stdin.read(),
            protocol,
            sys.stderr,
            cancellation=cancellation,
        )


def run_worker(
    input_text: str,
    protocol_stream: TextIO,
    diagnostics_stream: TextIO,
    *,
    service_factory: Callable[[], WorkerServices] | None = None,
    cancellation: readio_api.CancellationToken | None = None,
) -> int:
    debug = False
    job_kind = "audiobook"
    cancellation = cancellation or readio_api.CancellationToken()
    try:
        payload = json.loads(input_text)
        if not isinstance(payload, dict):
            raise InputValidationError("Worker input must be a JSON object.")
        debug_value = payload.pop("debug", False)
        if not isinstance(debug_value, bool):
            raise InputValidationError("Worker debug setting must be boolean.")
        debug = debug_value
        kind_value = payload.pop("kind", "audiobook")
        if kind_value not in {"audiobook", "document"}:
            raise InputValidationError("Worker job kind is unsupported.")
        job_kind = kind_value
        _emit(protocol_stream, {"type": "job.state", "state": "preparing"})
        with redirect_stdout(diagnostics_stream):
            services = (service_factory or _application_services)()
            if job_kind == "document":
                _run_document_job(
                    payload,
                    protocol_stream,
                    services,
                    cancellation,
                )
            else:
                submission = JobSubmissionModel.model_validate(payload)
                request = application_request(
                    submission.request, allow_managed_paths=True
                )
                overrides = application_overrides(submission.explicit_fields)
                prepared = services.conversion.prepare(request, overrides)
                _emit(
                    protocol_stream,
                    {
                        "type": "job.prepared",
                        "project": prepared.preparation.paths.root.as_posix(),
                        "output": (
                            prepared.resolved.request.output.as_posix()
                            if prepared.resolved.request.output is not None
                            else None
                        ),
                    },
                )
                _emit(protocol_stream, {"type": "job.state", "state": "running"})
                result = services.conversion.execute(
                    prepared,
                    on_progress=lambda event: _emit(
                        protocol_stream,
                        {"type": "workflow.event", "event": json_value(event)},
                    ),
                )
                _emit(
                    protocol_stream,
                    {"type": "job.result", "result": json_value(result)},
                )
        return 0
    except Exception as error:  # noqa: BLE001
        diagnostics_stream.write(f"Conversion worker failed: {type(error).__name__}\n")
        if debug:
            traceback.print_exc(file=diagnostics_stream)
        try:
            _emit(
                protocol_stream,
                {
                    "type": "job.error",
                    "kind": job_kind,
                    "error": json_value(error_view(error)),
                },
            )
        except OSError:
            return 1
        return 1


def _run_document_job(
    payload: dict[str, object],
    protocol_stream: TextIO,
    services: WorkerServices,
    cancellation: readio_api.CancellationToken,
) -> None:
    request_model = DocumentPreflightRequest.model_validate(payload.get("request"))
    request = readio_render_request(request_model)
    readio = getattr(services, "readio", None) or readio_api.Readio()
    try:
        plan = readio.inspect(request)
        _emit(
            protocol_stream,
            {
                "type": "job.prepared",
                "kind": "document",
                "project": None,
                "workspace": plan.workspace.as_posix() if plan.workspace else None,
                "output": plan.output.as_posix() if plan.output else None,
            },
        )
        _emit(protocol_stream, {"type": "job.state", "state": "running"})

        def emit_progress(event: object) -> None:
            _emit(
                protocol_stream,
                {"type": "workflow.event", "event": json_value(event)},
            )

        result = readio.render(
            request,
            on_progress=emit_progress,
            cancellation=cancellation,
        )
    except Exception as error:
        normalized = normalize_readio_error(
            error,
            category="document render failure",
        )
        if normalized is not None:
            raise normalized from error
        raise
    serialized = readio_api.render_result_to_dict(result)["result"]
    _emit(
        protocol_stream,
        {"type": "job.result", "kind": "document", "result": serialized},
    )


def _application_services() -> WorkerServices:
    from .app import _application_services as create_services

    return create_services()


def _emit(stream: TextIO, message: object) -> None:
    payload = json.dumps(
        json_value(message),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    stream.write(payload + "\n")
    stream.flush()


if __name__ == "__main__":
    raise SystemExit(main())
