"""Responsive JSONL worker loop with isolated workflow child processes."""

from __future__ import annotations

import multiprocessing
import queue
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol, TextIO

from .. import __version__
from .protocol import (
    PROTOCOL_VERSION,
    JsonObject,
    ProtocolError,
    ProtocolSession,
    RequestFrame,
    parse_request,
)
from .transport import JsonlReader, JsonlWriter

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_INPUT_QUEUE_SIZE = 64
_WORKFLOW_QUEUE_SIZE = 32
_OUTPUT_EVENT_QUEUE_SIZE = 64
_PROGRESS_INTERVAL_SECONDS = 0.25


class WorkflowRunner(Protocol):
    def __call__(
        self,
        method: str,
        params: JsonObject,
        cancellation: Any,
        emit: Callable[[str, JsonObject], None],
    ) -> JsonObject: ...


CapabilitiesProvider = Callable[[], JsonObject]


@dataclass
class _ActiveWorkflow:
    request_id: str
    job_id: str
    attempt_id: str
    process: Any
    messages: Any
    cancellation: Any
    pending_frame: JsonObject | None = None
    terminal: bool = False
    cancel_requested_at: float | None = None
    sequence: int = 0
    method: str = "render"
    pending_terminal_response: JsonObject | None = None


class _OutputPump:
    def __init__(self, writer: JsonlWriter) -> None:
        self._writer = writer
        self._control: queue.Queue[JsonObject] = queue.Queue()
        self._workflow: queue.Queue[JsonObject] = queue.Queue(
            maxsize=_OUTPUT_EVENT_QUEUE_SIZE
        )
        self._closing = threading.Event()
        self._failed: BaseException | None = None
        self._thread = threading.Thread(target=self._write_loop, daemon=True)
        self._thread.start()

    @property
    def failure(self) -> BaseException | None:
        return self._failed

    def submit_control(self, frame: JsonObject) -> None:
        self._control.put(frame)

    def submit_workflow(self, frame: JsonObject) -> bool:
        try:
            self._workflow.put_nowait(frame)
        except queue.Full:
            return False
        return True

    def close(self) -> None:
        self._closing.set()
        self._thread.join()

    def _write_loop(self) -> None:
        while (
            not self._closing.is_set()
            or not self._control.empty()
            or not self._workflow.empty()
        ):
            try:
                frame = self._control.get_nowait()
            except queue.Empty:
                try:
                    frame = self._workflow.get(timeout=0.02)
                except queue.Empty:
                    continue
            try:
                self._writer.write_frame(frame)
            except (OSError, ValueError, TypeError) as error:
                self._failed = error
                return


def serve_jsonl_worker(
    input_stream: BinaryIO,
    output_stream: BinaryIO,
    diagnostics_stream: TextIO,
    *,
    workflow_runner: WorkflowRunner | None = None,
    capabilities_provider: CapabilitiesProvider | None = None,
    worker_id: str | None = None,
    cancel_grace_seconds: float = 5.0,
) -> int:
    """Serve one protocol session. Rendering, when configured, runs in a child."""
    if cancel_grace_seconds < 0:
        raise ValueError("cancel_grace_seconds must not be negative")
    reader = JsonlReader(input_stream)
    output = _OutputPump(JsonlWriter(output_stream))
    incoming: queue.Queue[object] = queue.Queue(maxsize=_INPUT_QUEUE_SIZE)
    input_thread = threading.Thread(
        target=_read_input, args=(reader, incoming), daemon=True
    )
    input_thread.start()
    session = ProtocolSession()
    active: _ActiveWorkflow | None = None
    stop_requested = False
    input_closed = False
    exit_code = 0
    selected_worker_id = worker_id or uuid.uuid4().hex
    selected_capabilities = capabilities_provider or _default_capabilities

    try:
        while not stop_requested or active is not None:
            if output.failure is not None:
                _diagnostic(diagnostics_stream, "protocol output stream failed")
                exit_code = 1
                break
            if active is not None:
                active = _poll_workflow(
                    active,
                    session,
                    output,
                    cancel_grace_seconds=cancel_grace_seconds,
                )
            if input_closed and active is None:
                break

            try:
                item = incoming.get(timeout=0.01)
            except queue.Empty:
                continue
            if item is _INPUT_EOF:
                input_closed = True
                if active is not None and not active.terminal:
                    _request_cancel(active)
                continue
            if isinstance(item, ProtocolError):
                _diagnostic(diagnostics_stream, f"protocol input rejected: {item.code}")
                exit_code = 1
                input_closed = True
                if active is not None and not active.terminal:
                    _request_cancel(active)
                continue
            if not isinstance(item, dict) or item.get("type") != "request":
                _diagnostic(diagnostics_stream, "worker accepts request frames only")
                exit_code = 1
                input_closed = True
                if active is not None and not active.terminal:
                    _request_cancel(active)
                continue

            try:
                request = session.accept_request(item)
            except ProtocolError as error:
                rejected_request = _request_for_error(item)
                if rejected_request is None:
                    _diagnostic(diagnostics_stream, f"request rejected: {error.code}")
                    exit_code = 1
                    input_closed = True
                    continue
                if session.has_seen_request_id(rejected_request.request_id):
                    _diagnostic(
                        diagnostics_stream, "duplicate request ID; closing session"
                    )
                    exit_code = 1
                    input_closed = True
                    if active is not None and not active.terminal:
                        _request_cancel(active)
                    continue
                output.submit_control(
                    _response_error(
                        rejected_request.request_id, error.code, error.message
                    )
                )
                if error.code == "unsupported_protocol":
                    stop_requested = True
                continue

            active, should_stop = _dispatch_request(
                request,
                active,
                session,
                output,
                worker_id=selected_worker_id,
                workflow_runner=workflow_runner,
                capabilities_provider=selected_capabilities,
            )
            stop_requested = stop_requested or should_stop

        if active is not None:
            _terminate_workflow(active)
    finally:
        output.close()
    return exit_code


def _dispatch_request(
    request: RequestFrame,
    active: _ActiveWorkflow | None,
    session: ProtocolSession,
    output: _OutputPump,
    *,
    worker_id: str,
    workflow_runner: WorkflowRunner | None,
    capabilities_provider: CapabilitiesProvider,
) -> tuple[_ActiveWorkflow | None, bool]:
    if request.method == "hello":
        _dispatch_hello(
            request, session, output, worker_id, workflow_runner is not None
        )
    elif request.method == "ping":
        _dispatch_ping(request, active, session, output)
    elif request.method == "capabilities":
        _dispatch_capabilities(request, session, output, capabilities_provider)
    elif request.method == "cancel":
        active = _cancel_request(request, active, session, output)
    elif request.method == "shutdown":
        return active, _dispatch_shutdown(request, active, session, output)
    elif request.method in {
        "inspect_source",
        "resolve_setup",
        "preflight",
        "render",
        "inspect_state",
        "inventory",
    }:
        active = _dispatch_application_method(
            request, active, session, output, workflow_runner
        )
    else:
        _respond_error(
            session,
            output,
            request,
            "method_not_found",
            f"worker method {request.method!r} is not supported",
            category="protocol",
        )
    return active, False


def _dispatch_hello(
    request: RequestFrame,
    session: ProtocolSession,
    output: _OutputPump,
    worker_id: str,
    render_available: bool,
) -> None:
    features = ["ping", "capabilities", "cancel", "shutdown"]
    if render_available:
        features.extend(["inspect_source", "resolve_setup", "preflight", "render"])
        features.extend(["inspect_state", "inventory"])
    _respond(
        session,
        output,
        request,
        {
            "version": session.negotiated_version,
            "worker_id": worker_id,
            "implementation_version": __version__,
            "features": features,
        },
    )


def _dispatch_ping(
    request: RequestFrame,
    active: _ActiveWorkflow | None,
    session: ProtocolSession,
    output: _OutputPump,
) -> None:
    if request.params:
        _respond_error(
            session, output, request, "invalid_request", "ping takes no parameters"
        )
        return
    _respond(
        session,
        output,
        request,
        {
            "live": True,
            "active_attempt": (
                active.attempt_id
                if active is not None and not active.terminal
                else None
            ),
        },
    )


def _dispatch_capabilities(
    request: RequestFrame,
    session: ProtocolSession,
    output: _OutputPump,
    provider: CapabilitiesProvider,
) -> None:
    if request.params:
        _respond_error(
            session,
            output,
            request,
            "invalid_request",
            "capabilities takes no parameters",
        )
        return
    try:
        result = provider()
    except Exception as error:  # noqa: BLE001
        _respond_error(
            session,
            output,
            request,
            "capabilities_unavailable",
            _safe_error_message(error),
            category="runtime",
        )
        return
    _respond(session, output, request, result)


def _dispatch_shutdown(
    request: RequestFrame,
    active: _ActiveWorkflow | None,
    session: ProtocolSession,
    output: _OutputPump,
) -> bool:
    if request.params:
        _respond_error(
            session,
            output,
            request,
            "invalid_request",
            "shutdown takes no parameters",
        )
        return False
    if active is not None and not active.terminal:
        _respond_error(
            session,
            output,
            request,
            "worker_busy",
            "worker cannot shut down while a workflow is active",
            category="worker",
            retryable=True,
        )
        return False
    _respond(session, output, request, {"stopping": True})
    return True


def _dispatch_application_method(
    request: RequestFrame,
    active: _ActiveWorkflow | None,
    session: ProtocolSession,
    output: _OutputPump,
    runner: WorkflowRunner | None,
) -> _ActiveWorkflow | None:
    if runner is None:
        _respond_error(
            session,
            output,
            request,
            "method_unavailable",
            "application methods are unavailable until "
            "an application workflow is configured",
            category="worker",
        )
        return active
    if active is not None:
        _respond_error(
            session,
            output,
            request,
            "worker_busy",
            "worker already has an active workflow",
            category="worker",
            retryable=True,
        )
        return active
    active = _start_workflow(request, runner, session)
    if (
        active.terminal
        and active.pending_frame is not None
        and output.submit_workflow(active.pending_frame)
    ):
        return None
    return active


_INPUT_EOF = object()


def _read_input(reader: JsonlReader, incoming: queue.Queue[object]) -> None:
    while True:
        try:
            frame = reader.read_frame()
        except ProtocolError as error:
            incoming.put(error)
            return
        if frame is None:
            incoming.put(_INPUT_EOF)
            return
        incoming.put(frame)


def _start_workflow(
    request: RequestFrame, runner: WorkflowRunner, session: ProtocolSession
) -> _ActiveWorkflow:
    default_id = request.request_id if request.method != "render" else None
    job_id = request.params.get("job_id", default_id)
    attempt_id = request.params.get("attempt_id", default_id)
    if not isinstance(job_id, str) or _ID.fullmatch(job_id) is None:
        frame = session.complete_response(
            _response_error(
                request.request_id,
                "invalid_request",
                f"{request.method} requires a valid job_id",
                category="request",
            )
        )
        return _ActiveWorkflow(
            request.request_id,
            "invalid",
            "invalid",
            None,
            None,
            None,
            pending_frame=frame,
            terminal=True,
        )
    if not isinstance(attempt_id, str) or _ID.fullmatch(attempt_id) is None:
        frame = session.complete_response(
            _response_error(
                request.request_id,
                "invalid_request",
                f"{request.method} requires a valid attempt_id",
                category="request",
            )
        )
        return _ActiveWorkflow(
            request.request_id,
            job_id,
            "invalid",
            None,
            None,
            None,
            pending_frame=frame,
            terminal=True,
        )

    context = multiprocessing.get_context("spawn")
    messages = context.Queue(maxsize=_WORKFLOW_QUEUE_SIZE)
    cancellation = context.Event()
    process = context.Process(
        target=_workflow_process_entry,
        args=(runner, request.method, request.params, cancellation, messages),
        name=f"ttsforge-workflow-{attempt_id}",
        daemon=False,
    )
    try:
        process.start()
    except (OSError, RuntimeError, TypeError, ValueError):
        messages.close()
        frame = session.complete_response(
            _response_error(
                request.request_id,
                "workflow_start_failed",
                "worker could not start the isolated workflow process",
                category="worker",
                retryable=True,
            )
        )
        return _ActiveWorkflow(
            request.request_id,
            job_id,
            attempt_id,
            None,
            None,
            None,
            pending_frame=frame,
            terminal=True,
        )
    return _ActiveWorkflow(
        request.request_id,
        job_id,
        attempt_id,
        process,
        messages,
        cancellation,
        method=request.method,
    )


def _workflow_process_entry(
    runner: WorkflowRunner,
    method: str,
    params: JsonObject,
    cancellation: Any,
    messages: Any,
) -> None:
    last_progress_at: float | None = None
    last_progress_stage: object = None

    def emit(event: str, data: JsonObject) -> None:
        nonlocal last_progress_at, last_progress_stage
        if event == "workflow.progress":
            now = time.monotonic()
            stage = data.get("stage")
            kind = data.get("kind")
            stage_boundary = last_progress_at is None or stage != last_progress_stage
            terminal_kind = kind in {
                "stage.started",
                "stage.completed",
                "stage.reused",
                "stage.failed",
                "stage.error",
                "workflow.completed",
                "workflow.failed",
                "workflow.cancelled",
            }
            if (
                not stage_boundary
                and not terminal_kind
                and last_progress_at is not None
                and now - last_progress_at < _PROGRESS_INTERVAL_SECONDS
            ):
                return
            last_progress_at = now
            last_progress_stage = stage
        messages.put({"kind": "event", "event": event, "data": data})

    try:
        result = runner(method, params, cancellation, emit)
        if not isinstance(result, dict):
            raise TypeError("workflow runner result must be a JSON object")
        messages.put({"kind": "result", "result": result})
    except Exception as error:  # noqa: BLE001
        if cancellation.is_set():
            payload = {
                "code": "cancelled",
                "message": "workflow was cancelled",
                "category": "cancellation",
                "retryable": False,
            }
        else:
            payload = _structured_error(error)
        messages.put({"kind": "error", "error": payload})


def _poll_workflow(
    active: _ActiveWorkflow,
    session: ProtocolSession,
    output: _OutputPump,
    *,
    cancel_grace_seconds: float,
) -> _ActiveWorkflow | None:
    if active.pending_frame is not None:
        if not output.submit_workflow(active.pending_frame):
            return active
        active.pending_frame = None
    if active.pending_terminal_response is not None:
        if not output.submit_workflow(active.pending_terminal_response):
            return active
        active.pending_terminal_response = None
    if active.terminal:
        return None if _close_workflow_process(active) else active

    cancellation_expired = (
        active.cancel_requested_at is not None
        and time.monotonic() - active.cancel_requested_at >= cancel_grace_seconds
    )
    try:
        message = active.messages.get_nowait()
    except queue.Empty:
        if cancellation_expired and active.process.is_alive():
            return _terminate_cancelled_workflow(active, session)
        if active.process.exitcode is not None:
            try:
                message = active.messages.get(timeout=0.02)
            except queue.Empty:
                return _finish_workflow(
                    active,
                    session,
                    _response_error(
                        active.request_id,
                        "internal_error",
                        "workflow process exited without a terminal result",
                        category="worker",
                    ),
                    event="workflow.failed",
                    event_data={"state": "failed", "code": "internal_error"},
                )
        else:
            return active

    if not isinstance(message, dict):
        active.process.terminate()
        return _finish_workflow(
            active,
            session,
            _response_error(
                active.request_id,
                "internal_error",
                "workflow process returned an invalid message",
                category="worker",
            ),
            event="workflow.failed",
            event_data={"state": "failed", "code": "internal_error"},
        )

    kind = message.get("kind")
    if cancellation_expired and kind == "event":
        return _terminate_cancelled_workflow(active, session)
    if kind == "event":
        try:
            active.pending_frame = _workflow_event_frame(
                active,
                session,
                message.get("event"),
                message.get("data"),
            )
        except ProtocolError:
            active.process.terminate()
            return _finish_workflow(
                active,
                session,
                _response_error(
                    active.request_id,
                    "internal_error",
                    "workflow process emitted an invalid event",
                    category="worker",
                ),
                event="workflow.failed",
                event_data={"state": "failed", "code": "internal_error"},
            )
        return active
    event: str | None
    event_data: JsonObject | None

    if kind == "result" and isinstance(message.get("result"), dict):
        terminal = {
            "v": PROTOCOL_VERSION,
            "type": "response",
            "id": active.request_id,
            "result": message["result"],
        }
        event = "workflow.completed" if active.method == "render" else None
        event_data = {"state": "completed"} if event is not None else None
    elif kind == "error" and isinstance(message.get("error"), dict):
        error = message["error"]
        terminal = {
            "v": PROTOCOL_VERSION,
            "type": "response",
            "id": active.request_id,
            "error": error,
        }
        code = error.get("code")
        category = error.get("category")
        cancelled = code == "cancelled"
        event = (
            ("workflow.cancelled" if cancelled else "workflow.failed")
            if active.method == "render"
            else None
        )
        event_data = (
            {
                "state": "cancelled" if cancelled else "failed",
                "code": code if isinstance(code, str) else "internal_error",
                "category": category if isinstance(category, str) else "workflow",
            }
            if event is not None
            else None
        )
    else:
        active.process.terminate()
        terminal = _response_error(
            active.request_id,
            "internal_error",
            "workflow process returned an invalid terminal result",
            category="worker",
        )
        event = "workflow.failed" if active.method == "render" else None
        event_data = {"state": "failed", "code": "internal_error"} if event else None

    return _finish_workflow(
        active, session, terminal, event=event, event_data=event_data
    )


def _workflow_event_frame(
    active: _ActiveWorkflow,
    session: ProtocolSession,
    event: object,
    data: object,
) -> JsonObject:
    active.sequence += 1
    frame = {
        "v": PROTOCOL_VERSION,
        "type": "event",
        "id": active.request_id,
        "job_id": active.job_id,
        "attempt_id": active.attempt_id,
        "seq": active.sequence,
        "event": event,
        "data": data,
    }
    try:
        parsed = session.accept_event(frame)
    except ProtocolError:
        active.sequence -= 1
        raise
    return parsed.to_dict()


def _finish_workflow(
    active: _ActiveWorkflow,
    session: ProtocolSession,
    response: JsonObject,
    *,
    event: str | None = None,
    event_data: JsonObject | None = None,
) -> _ActiveWorkflow:
    if active.method == "render" and event is not None and event_data is not None:
        active.pending_frame = _workflow_event_frame(active, session, event, event_data)
        active.pending_terminal_response = session.complete_response(response)
    else:
        active.pending_frame = session.complete_response(response)
    active.terminal = True
    return active


def _terminate_cancelled_workflow(
    active: _ActiveWorkflow, session: ProtocolSession
) -> _ActiveWorkflow:
    if active.process.is_alive():
        active.process.terminate()
    return _finish_workflow(
        active,
        session,
        _response_error(
            active.request_id,
            "cancelled",
            "workflow process was terminated after cancellation",
            category="cancellation",
        ),
        event="workflow.cancelled" if active.method == "render" else None,
        event_data={"state": "cancelled", "code": "cancelled"}
        if active.method == "render"
        else None,
    )


def _cancel_request(
    request: RequestFrame,
    active: _ActiveWorkflow | None,
    session: ProtocolSession,
    output: _OutputPump,
) -> _ActiveWorkflow | None:
    params = request.params
    attempt_id = params.get("attempt_id")
    if set(params) != {"attempt_id"} or not isinstance(attempt_id, str):
        _respond_error(
            session,
            output,
            request,
            "invalid_request",
            "cancel requires exactly one attempt_id",
            category="request",
        )
    elif active is None or active.attempt_id != attempt_id or active.terminal:
        _respond_error(
            session,
            output,
            request,
            "attempt_not_found",
            "no cancellable workflow matches the attempt_id",
            category="cancellation",
        )
    else:
        _request_cancel(active)
        _respond(session, output, request, {"attempt_id": attempt_id, "accepted": True})
    return active


def _request_cancel(active: _ActiveWorkflow) -> None:
    if active.cancel_requested_at is None:
        active.cancel_requested_at = time.monotonic()
        active.cancellation.set()


def _respond(
    session: ProtocolSession,
    output: _OutputPump,
    request: RequestFrame,
    result: JsonObject,
) -> None:
    output.submit_control(
        session.complete_response(
            {
                "v": session.negotiated_version,
                "type": "response",
                "id": request.request_id,
                "result": result,
            }
        )
    )


def _respond_error(
    session: ProtocolSession,
    output: _OutputPump,
    request: RequestFrame,
    code: str,
    message: str,
    *,
    category: str = "worker",
    retryable: bool = False,
) -> None:
    output.submit_control(
        session.complete_response(
            _response_error(
                request.request_id,
                code,
                message,
                category=category,
                retryable=retryable,
            )
        )
    )


def _response_error(
    request_id: str,
    code: str,
    message: str,
    *,
    category: str = "worker",
    retryable: bool = False,
) -> JsonObject:
    return {
        "v": PROTOCOL_VERSION,
        "type": "response",
        "id": request_id,
        "error": {
            "code": code,
            "message": message,
            "category": category,
            "retryable": retryable,
        },
    }


def _request_for_error(value: JsonObject) -> RequestFrame | None:
    try:
        return parse_request(value)
    except ProtocolError:
        return None


def _structured_error(error: Exception) -> JsonObject:
    if isinstance(error, ProtocolError):
        return {
            "code": error.code,
            "message": error.message,
            "category": "protocol",
            "retryable": False,
        }
    from ..application import error_view

    view = error_view(error).to_dict()
    code = view.get("code")
    category = view.get("category")
    stage = view.get("stage")
    package = view.get("package")
    details = view.get("details")
    result: JsonObject = {
        "code": code if isinstance(code, str) and code else "internal_error",
        "message": view.get("message", "An unexpected error occurred."),
        "category": category if isinstance(category, str) and category else "workflow",
        "retryable": False,
    }
    if isinstance(stage, str):
        result["stage"] = stage
    if isinstance(package, str):
        result["package"] = package
    if isinstance(details, dict):
        result["details"] = details
    return result


def _safe_error_message(error: Exception) -> str:
    from ..application import error_view

    return error_view(error).message


def _default_capabilities() -> JsonObject:
    from dataclasses import asdict

    from ..application.service import AudiobookApplicationService
    from ..readio_backend import ReadioBackend, create_readio
    from ..runtime import runtime_status

    backend = ReadioBackend(create_readio())
    capabilities = AudiobookApplicationService(backend).capabilities()
    return {
        "schema": "ttsforge-worker-capabilities",
        "version": 1,
        "runtime_fingerprint": runtime_status()["runtime_fingerprint"],
        "audiobook": asdict(capabilities),
        "model_inventory": {
            "performed": False,
            "reason": "Capability discovery does not load or enumerate model assets.",
        },
        "artifact_inventory": {
            "source": "Readio public workflow artifact references",
            "portability": "unknown",
            "import_supported": False,
            "reason": "Readio does not certify artifact relocation.",
        },
        "hardware_support_certified": False,
    }


def _close_workflow_process(active: _ActiveWorkflow) -> bool:
    if active.process is None:
        return True
    active.process.join(timeout=0.1)
    if active.process.is_alive():
        return False
    active.process.close()
    active.messages.close()
    return True


def _terminate_workflow(active: _ActiveWorkflow) -> None:
    if active.process is None:
        return
    if active.process.is_alive():
        active.process.terminate()
        active.process.join(timeout=1)
    if not active.process.is_alive():
        active.process.close()
        active.messages.close()


def _diagnostic(stream: TextIO, message: str) -> None:
    stream.write(f"{message}\n")
    stream.flush()
