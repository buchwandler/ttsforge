from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from ttsforge.worker import (
    JsonlReader,
    JsonlWriter,
    ProtocolError,
    ProtocolSession,
    resolve_workspace_path,
)

REPOSITORY_ROOT = Path(__file__).parents[1]
FIXTURE_PATH = Path(__file__).parent / "fixtures/worker_protocol_v1.jsonl"


def _hello(request_id: str = "r1", versions: list[int] | None = None) -> dict[str, Any]:
    return {
        "v": 1,
        "type": "request",
        "id": request_id,
        "method": "hello",
        "params": {"supported_versions": versions or [1]},
    }


def test_protocol_schema_validates_shared_jsonl_fixtures() -> None:
    schema_path = REPOSITORY_ROOT / "schemas/ttsforge-worker-protocol-v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    frames = [
        json.loads(line)
        for line in FIXTURE_PATH.read_text(encoding="utf-8").splitlines()
    ]

    assert len(frames) == 5
    for frame in frames:
        validator.validate(frame)
    with pytest.raises(jsonschema.ValidationError):
        validator.validate({**frames[0], "unexpected": True})


def test_jsonl_reader_and_writer_round_trip_shared_fixture() -> None:
    source = FIXTURE_PATH.read_bytes()
    reader = JsonlReader(io.BytesIO(source))
    frames = []
    while (frame := reader.read_frame()) is not None:
        frames.append(frame)

    output = io.BytesIO()
    writer = JsonlWriter(output)
    for frame in frames:
        writer.write_frame(frame)

    assert output.getvalue().splitlines() == source.splitlines()
    assert reader.read_frame() is None


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (
            b'{"v":1,"v":1,"type":"request","id":"r1","method":"ping","params":{}}\n',
            "duplicate_json_field",
        ),
        (
            b'{"v":1,"type":"request","id":"r1","method":"ping","params":{},"extra":1}\n',
            "invalid_envelope",
        ),
        (
            b'{"v":1,"type":"request","id":"bad id","method":"ping","params":{}}\n',
            "invalid_envelope",
        ),
        (
            b'{"v":1,"type":"request","id":"r1","method":"ping","params":{"x":NaN}}\n',
            "invalid_json",
        ),
        (b"\xff\n", "invalid_json"),
    ],
)
def test_jsonl_reader_rejects_malformed_frames(payload: bytes, code: str) -> None:
    with pytest.raises(ProtocolError) as error:
        JsonlReader(io.BytesIO(payload)).read_frame()

    assert error.value.code == code


def test_jsonl_reader_requires_complete_newline_terminated_frames() -> None:
    payload = b'{"v":1,"type":"request","id":"r1","method":"ping","params":{}}'
    with pytest.raises(ProtocolError, match="incomplete_frame"):
        JsonlReader(io.BytesIO(payload)).read_frame()


def test_jsonl_transport_enforces_frame_size_for_read_and_write() -> None:
    frame = {
        "v": 1,
        "type": "request",
        "id": "r1",
        "method": "render",
        "params": {"payload": "x" * 100},
    }
    encoded = json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n"

    with pytest.raises(ProtocolError, match="frame_too_large"):
        JsonlReader(io.BytesIO(encoded), max_frame_bytes=80).read_frame()
    with pytest.raises(ProtocolError, match="frame_too_large"):
        JsonlWriter(io.BytesIO(), max_frame_bytes=80).write_frame(frame)


def test_session_negotiates_unique_ids_and_single_terminal_responses() -> None:
    session = ProtocolSession()
    hello = session.accept_request(_hello())
    assert hello.method == "hello"
    assert session.negotiated_version == 1

    output = io.BytesIO()
    writer = JsonlWriter(output)
    session.write_response(
        writer,
        {"v": 1, "type": "response", "id": "r1", "result": {"version": 1}},
    )
    render = session.accept_request(
        {
            "v": 1,
            "type": "request",
            "id": "r2",
            "method": "render",
            "params": {"request_file": "input/request.json"},
        }
    )
    assert render.request_id == "r2"

    event = {
        "v": 1,
        "type": "event",
        "id": "r2",
        "job_id": "j1",
        "attempt_id": "a1",
        "seq": 1,
        "event": "workflow.progress",
        "data": {"current": 1},
    }
    session.write_event(writer, event)
    session.write_response(
        writer,
        {"v": 1, "type": "response", "id": "r2", "result": {"state": "completed"}},
    )

    assert session.active_request_ids == frozenset()
    with pytest.raises(ProtocolError, match="duplicate_request_id"):
        session.accept_request(
            {
                "v": 1,
                "type": "request",
                "id": "r2",
                "method": "ping",
                "params": {},
            }
        )
    with pytest.raises(ProtocolError, match="unknown_request_id"):
        session.write_response(
            writer,
            {"v": 1, "type": "response", "id": "r2", "result": {}},
        )


def test_session_requires_hello_and_rejects_unoffered_protocol() -> None:
    session = ProtocolSession()
    with pytest.raises(ProtocolError, match="hello_required"):
        session.accept_request(
            {"v": 1, "type": "request", "id": "r1", "method": "ping", "params": {}}
        )

    with pytest.raises(ProtocolError, match="unsupported_protocol"):
        session.accept_request(_hello(versions=[2]))
    assert session.negotiated_version is None


def test_session_requires_monotonic_event_sequence() -> None:
    session = ProtocolSession()
    session.accept_request(_hello())
    session.accept_request(
        {"v": 1, "type": "request", "id": "r2", "method": "render", "params": {}}
    )
    event = {
        "v": 1,
        "type": "event",
        "id": "r2",
        "job_id": "j1",
        "attempt_id": "a1",
        "seq": 1,
        "event": "workflow.progress",
        "data": {},
    }
    assert session.accept_event(event).sequence == 1
    with pytest.raises(ProtocolError, match="event_sequence"):
        session.accept_event({**event, "seq": 3})


def test_workspace_paths_reject_traversal_absolute_paths_and_escaping_symlinks(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    request_file = workspace / "input" / "request.json"
    request_file.parent.mkdir()
    request_file.write_text("{}", encoding="utf-8")
    assert resolve_workspace_path(workspace, "input/request.json") == request_file

    for unsafe in (
        "../outside",
        "/etc/passwd",
        "C:/outside",
        "input//request.json",
        "input/./request.json",
    ):
        with pytest.raises(ProtocolError, match="unsafe_path"):
            resolve_workspace_path(workspace, unsafe)

    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is not supported")
    with pytest.raises(ProtocolError, match="unsafe_path"):
        resolve_workspace_path(workspace, "escape/secret.txt", must_exist=False)


def test_reserved_stdout_redirects_library_prints_to_stderr() -> None:
    script = """\
import sys
from ttsforge.worker import JsonlWriter, reserve_protocol_stdout
with reserve_protocol_stdout() as protocol:
    print("third-party diagnostic")
    JsonlWriter(protocol).write_frame(
        {"v": 1, "type": "response", "id": "r1", "result": {}}
    )
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0
    assert result.stdout == '{"v":1,"type":"response","id":"r1","result":{}}\n'
    assert "third-party diagnostic" in result.stderr
