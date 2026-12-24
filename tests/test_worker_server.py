from __future__ import annotations

import io
import json
import multiprocessing
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from ttsforge.worker.server import _workflow_process_entry, serve_jsonl_worker


def _request(
    request_id: str,
    method: str,
    params: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "v": 1,
        "type": "request",
        "id": request_id,
        "method": method,
        "params": params or {},
    }


def _hello() -> dict[str, object]:
    return _request("hello-1", "hello", {"supported_versions": [1]})


def _encode_frames(frames: list[dict[str, object]]) -> bytes:
    return b"".join(
        json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n"
        for frame in frames
    )


def _run_session(
    frames: list[dict[str, object]],
    *,
    workflow_runner: Any = None,
    capabilities_provider: Any = None,
    cancel_grace_seconds: float = 0.5,
) -> tuple[int, list[dict[str, Any]], str]:
    output = io.BytesIO()
    diagnostics = io.StringIO()
    result = serve_jsonl_worker(
        io.BytesIO(_encode_frames(frames)),
        output,
        diagnostics,
        workflow_runner=workflow_runner,
        capabilities_provider=capabilities_provider,
        worker_id="worker-test",
        cancel_grace_seconds=cancel_grace_seconds,
    )
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    return result, messages, diagnostics.getvalue()


def _cancellable_runner(
    method: str, params: dict[str, object], cancellation: Any, emit: Any
) -> dict[str, object]:
    del method, params
    emit("workflow.progress", {"stage": "render", "current": 1, "total": 2})
    if cancellation.wait(2):
        raise RuntimeError("private engine failure detail")
    return {"state": "completed"}


def _slow_runner(
    method: str, params: dict[str, object], cancellation: Any, emit: Any
) -> dict[str, object]:
    del method, params, emit
    time.sleep(0.15)
    return {"state": "completed", "cancel_observed": cancellation.is_set()}


def _fast_runner(
    method: str, params: dict[str, object], cancellation: Any, emit: Any
) -> dict[str, object]:
    del method, params, cancellation, emit
    return {"state": "completed"}


def _progress_burst_runner(
    method: str, params: dict[str, object], cancellation: Any, emit: Any
) -> dict[str, object]:
    del method, params, cancellation
    for current in range(12):
        emit(
            "workflow.progress",
            {
                "stage": "compile",
                "kind": "stage.progress",
                "current": current,
                "total": 12,
            },
        )
    emit(
        "workflow.progress",
        {"stage": "compile", "kind": "stage.completed", "current": 12, "total": 12},
    )
    emit(
        "workflow.progress",
        {"stage": "render", "kind": "stage.started", "current": None, "total": None},
    )
    return {"state": "completed"}


def test_progress_throttle_preserves_stage_boundaries_and_completion() -> None:
    messages: queue.Queue[dict[str, object]] = queue.Queue()
    _workflow_process_entry(
        _progress_burst_runner, "render", {}, threading.Event(), messages
    )
    frames = [messages.get_nowait() for _ in range(messages.qsize())]
    events = [frame for frame in frames if frame.get("kind") == "event"]

    event_kinds = []
    for event in events:
        data = event["data"]
        assert isinstance(data, dict)
        event_kinds.append(data["kind"])
    assert event_kinds == ["stage.progress", "stage.completed", "stage.started"]
    assert frames[-1] == {"kind": "result", "result": {"state": "completed"}}


def _flood_runner(
    method: str, params: dict[str, object], cancellation: Any, emit: Any
) -> dict[str, object]:
    del method, params
    for index in range(1_000):
        if cancellation.is_set():
            raise RuntimeError("cancelled")
        emit("workflow.trace", {"index": index, "padding": "x" * 8_192})
    return {"state": "completed"}


def test_worker_hello_ping_capabilities_and_shutdown() -> None:
    capability_calls = 0

    def capabilities() -> dict[str, object]:
        nonlocal capability_calls
        capability_calls += 1
        return {"runtime_fingerprint": "sha256:test", "engines": ["engine-a"]}

    result, messages, diagnostics = _run_session(
        [
            _hello(),
            _request("ping-1", "ping"),
            _request("cap-1", "capabilities"),
            _request("shutdown-1", "shutdown"),
        ],
        capabilities_provider=capabilities,
    )

    assert result == 0
    assert diagnostics == ""
    assert [message["id"] for message in messages] == [
        "hello-1",
        "ping-1",
        "cap-1",
        "shutdown-1",
    ]
    assert messages[0]["result"]["worker_id"] == "worker-test"
    assert "render" not in messages[0]["result"]["features"]
    assert messages[1]["result"] == {"live": True, "active_attempt": None}
    assert messages[2]["result"]["engines"] == ["engine-a"]
    assert messages[3]["result"] == {"stopping": True}
    assert capability_calls == 1


def test_worker_dispatches_application_methods_without_render_ids() -> None:
    result, messages, diagnostics = _run_session(
        [_hello(), _request("inspect-1", "inspect_source")],
        workflow_runner=_fast_runner,
    )

    assert result == 0
    assert diagnostics == ""
    features = messages[0]["result"]["features"]
    assert {
        "inspect_source",
        "resolve_setup",
        "preflight",
        "render",
        "inspect_state",
        "inventory",
    }.issubset(features)
    assert messages[1]["result"] == {"state": "completed"}


def test_worker_keeps_control_responsive_and_emits_one_cancel_terminal() -> None:
    result, messages, diagnostics = _run_session(
        [
            _hello(),
            _request(
                "render-1",
                "render",
                {"job_id": "job-1", "attempt_id": "attempt-1"},
            ),
            _request("ping-2", "ping"),
            _request("cancel-1", "cancel", {"attempt_id": "attempt-1"}),
        ],
        workflow_runner=_cancellable_runner,
    )

    assert result == 0
    assert diagnostics == ""
    ping = next(message for message in messages if message["id"] == "ping-2")
    cancel = next(message for message in messages if message["id"] == "cancel-1")
    render_terminal = [
        message
        for message in messages
        if message["id"] == "render-1" and message["type"] == "response"
    ]
    events = [message for message in messages if message["type"] == "event"]
    assert ping["result"]["active_attempt"] == "attempt-1"
    assert cancel["result"] == {"attempt_id": "attempt-1", "accepted": True}
    assert len(render_terminal) == 1
    assert render_terminal[0]["error"]["code"] == "cancelled"
    assert [event["seq"] for event in events] == [1, 2]
    assert [event["event"] for event in events] == [
        "workflow.progress",
        "workflow.cancelled",
    ]
    assert messages.index(events[-1]) < messages.index(render_terminal[0])
    assert "private engine failure detail" not in json.dumps(messages)
    assert not any(
        child.name.startswith("ttsforge-workflow-")
        for child in multiprocessing.active_children()
    )


def test_worker_rejects_shutdown_while_workflow_is_active() -> None:
    result, messages, diagnostics = _run_session(
        [
            _hello(),
            _request(
                "render-1",
                "render",
                {"job_id": "job-1", "attempt_id": "attempt-1"},
            ),
            _request("shutdown-1", "shutdown"),
        ],
        workflow_runner=_slow_runner,
    )

    assert result == 0
    assert diagnostics == ""
    shutdown = next(message for message in messages if message["id"] == "shutdown-1")
    assert shutdown["error"]["code"] == "worker_busy"
    render = [
        message
        for message in messages
        if message["id"] == "render-1" and message["type"] == "response"
    ]
    assert len(render) == 1
    assert render[0]["result"]["state"] == "completed"
    terminal_event = next(
        message
        for message in messages
        if message.get("type") == "event"
        and message.get("id") == "render-1"
        and message.get("event") == "workflow.completed"
    )
    assert terminal_event["seq"] == 1
    assert messages.index(terminal_event) < messages.index(render[0])


def test_cancel_completion_race_keeps_exactly_one_render_terminal() -> None:
    result, messages, diagnostics = _run_session(
        [
            _hello(),
            _request(
                "render-1",
                "render",
                {"job_id": "job-1", "attempt_id": "attempt-1"},
            ),
            _request("cancel-1", "cancel", {"attempt_id": "attempt-1"}),
        ],
        workflow_runner=_fast_runner,
    )

    assert result == 0
    assert diagnostics == ""
    terminals = [
        message
        for message in messages
        if message["id"] == "render-1" and message["type"] == "response"
    ]
    assert len(terminals) == 1
    assert (
        terminals[0].get("result", {}).get("state") == "completed"
        or terminals[0].get("error", {}).get("code") == "cancelled"
    )
    terminal_event = next(
        message
        for message in messages
        if message.get("type") == "event" and message.get("id") == "render-1"
    )
    expected_event = (
        "workflow.completed"
        if terminals[0].get("result") is not None
        else "workflow.cancelled"
    )
    assert terminal_event["event"] == expected_event
    assert messages.index(terminal_event) < messages.index(terminals[0])


def test_worker_command_keeps_stdout_protocol_only() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ttsforge.cli.app import cli_main; cli_main()",
            "worker",
            "--protocol",
            "jsonl",
        ],
        input=_encode_frames(
            [_hello(), _request("ping-1", "ping"), _request("bye", "shutdown")]
        ),
        capture_output=True,
        check=False,
        timeout=15,
    )
    messages = [json.loads(line) for line in result.stdout.splitlines()]

    assert result.returncode == 0
    assert [message["type"] for message in messages] == [
        "response",
        "response",
        "response",
    ]
    assert messages[1]["result"]["live"] is True
    assert result.stderr == b""


def test_worker_controls_progress_while_stdout_pipe_is_backpressured() -> None:
    input_read, input_write = os.pipe()
    output_read, output_write = os.pipe()
    input_stream = os.fdopen(input_read, "rb", buffering=0)
    output_stream = os.fdopen(output_write, "wb", buffering=0)
    input_writer = os.fdopen(input_write, "wb", buffering=0)
    diagnostics = io.StringIO()
    provider_called = threading.Event()
    finished = threading.Event()
    result: list[int] = []

    def capabilities() -> dict[str, object]:
        provider_called.set()
        return {"available": True}

    def serve() -> None:
        try:
            result.append(
                serve_jsonl_worker(
                    input_stream,
                    output_stream,
                    diagnostics,
                    workflow_runner=_flood_runner,
                    capabilities_provider=capabilities,
                    worker_id="worker-pipe",
                    cancel_grace_seconds=0.2,
                )
            )
        finally:
            input_stream.close()
            output_stream.close()
            finished.set()

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()
    input_writer.write(_encode_frames([_hello()]))
    input_writer.write(
        _encode_frames(
            [
                _request(
                    "render-1",
                    "render",
                    {"job_id": "job-1", "attempt_id": "attempt-1"},
                )
            ]
        )
    )
    time.sleep(0.25)
    input_writer.write(_encode_frames([_request("cap-1", "capabilities")]))
    input_writer.write(
        _encode_frames([_request("cancel-1", "cancel", {"attempt_id": "attempt-1"})])
    )
    input_writer.close()

    assert provider_called.wait(timeout=3)
    assert not finished.wait(timeout=0.05)

    output_data: list[bytes] = []

    def drain_output() -> None:
        chunks = []
        while chunk := os.read(output_read, 32 * 1024):
            chunks.append(chunk)
        output_data.append(b"".join(chunks))

    drain_thread = threading.Thread(target=drain_output, daemon=True)
    drain_thread.start()
    server_thread.join(timeout=10)
    drain_thread.join(timeout=10)
    os.close(output_read)

    assert not server_thread.is_alive()
    assert not drain_thread.is_alive()
    assert result == [0]
    messages = [json.loads(line) for line in output_data[0].splitlines()]
    assert any(message.get("id") == "cap-1" for message in messages)
    assert any(message.get("id") == "cancel-1" for message in messages)
    assert (
        sum(
            message.get("id") == "render-1" and message["type"] == "response"
            for message in messages
        )
        == 1
    )
