from __future__ import annotations

import json
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from ttsforge.application.errors import InputValidationError
from ttsforge.application.models import (
    AudiobookRequest,
    ConversionResultView,
    InputOverrides,
)
from ttsforge.server.job_store import SqliteJobStore
from ttsforge.server.jobs import JobManager, JobState
from ttsforge.server.models import DocumentPreflightRequest

_SUCCESS_WORKER = r"""
import json
import sys
payload = json.loads(sys.stdin.read())
assert payload["debug"] is False
sys.stderr.write("worker diagnostic\n")
messages = [
    {"type": "job.state", "state": "preparing"},
    {
        "type": "job.prepared",
        "project": "/books/book.ttsforge",
        "output": "/books/book.m4b",
    },
    {"type": "job.state", "state": "running"},
    {"type": "workflow.event", "event": {
        "stage": "render", "kind": "stage.progress", "package": "voicerender",
        "selector": "5-7", "current": 2, "total": 3,
        "elapsed_seconds": 4.5,
        "details": {"chapter_number": 6, "chapter_title": "Chapter six"}
    }},
    {"type": "job.result", "result": {
        "output": "/books/book.m4b", "workspace": "/books/book.ttsforge",
        "workspace_mode": "modern", "executed_stages": ["render", "export"],
        "reused_stages": ["convert"], "warnings": [], "variant": None
    }}
]
for message in messages:
    print(json.dumps(message), flush=True)
"""


def _request(tmp_path: Path) -> AudiobookRequest:
    return AudiobookRequest(source=tmp_path / "book.epub")


def _manager(
    worker_script: str,
    *,
    event_history_limit: int = 1000,
    max_terminal_jobs: int = 100,
    max_active_jobs: int = 1,
) -> JobManager:
    return JobManager(
        event_history_limit=event_history_limit,
        max_terminal_jobs=max_terminal_jobs,
        max_active_jobs=max_active_jobs,
        cancel_grace_seconds=0.2,
        worker_command=(sys.executable, "-u", "-c", worker_script),
    )


def _wait_for_state(
    manager: JobManager, job_id: str, state: JobState, timeout: float = 5.0
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = manager.get(job_id)
        if record.state is state:
            return record
        if record.state in {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}:
            break
        time.sleep(0.01)
    raise AssertionError(f"Job {job_id} did not reach state {state.value}.")


def test_worker_lifecycle_progress_and_bounded_event_sequence(tmp_path: Path) -> None:
    manager = _manager(_SUCCESS_WORKER, event_history_limit=3)
    try:
        submitted = manager.submit(
            _request(tmp_path), InputOverrides(frozenset({"source", "voice"}))
        )
        record = _wait_for_state(manager, submitted.id, JobState.COMPLETED)
        page = manager.events(submitted.id)
        later = manager.events(submitted.id, after=record.event_sequence - 1)

        assert submitted.state is JobState.QUEUED
        assert record.started_at is not None
        assert record.finished_at is not None
        assert record.project == Path("/books/book.ttsforge")
        assert record.output == Path("/books/book.m4b")
        assert record.progress is not None
        assert record.progress.current == 2
        assert record.progress.details["chapter_title"] == "Chapter six"
        assert record.result == ConversionResultView(
            output=Path("/books/book.m4b"),
            workspace=Path("/books/book.ttsforge"),
            workspace_mode="modern",
            executed_stages=("render", "export"),
            reused_stages=("convert",),
        )
        assert record.error is None
        assert [event.sequence for event in page.events] == [
            record.event_sequence - 2,
            record.event_sequence - 1,
            record.event_sequence,
        ]
        assert page.next == record.event_sequence
        assert page.first == record.event_sequence - 2
        assert page.truncated is True
        assert later.first == page.first
        assert later.truncated is False
        assert [event.sequence for event in later.events] == [record.event_sequence]
    finally:
        manager.shutdown()


def test_terminal_job_retention_and_list_pagination_preserve_active_jobs(
    tmp_path: Path,
) -> None:
    script = r"""
import json, sys, time
payload = json.loads(sys.stdin.read())
messages = [
    {"type": "job.state", "state": "preparing"},
    {"type": "job.prepared", "project": "/projects/job", "output": "/out.m4b"},
    {"type": "job.state", "state": "running"},
]
for message in messages:
    print(json.dumps(message), flush=True)
if payload["request"]["source"].endswith("active.epub"):
    time.sleep(30)
else:
    print(json.dumps({"type": "job.result", "result": {
        "output": "/out.m4b", "workspace": "/projects/job",
        "workspace_mode": "modern", "executed_stages": [],
        "reused_stages": [], "warnings": [], "variant": None
    }}), flush=True)
"""
    manager = _manager(script, max_terminal_jobs=2, max_active_jobs=2)
    try:
        active = manager.submit(AudiobookRequest(source=tmp_path / "active.epub"))
        _wait_for_state(manager, active.id, JobState.RUNNING)
        completed = []
        for index in range(4):
            record = manager.submit(
                AudiobookRequest(source=tmp_path / f"complete-{index}.epub")
            )
            completed.append(record.id)
            _wait_for_state(manager, record.id, JobState.COMPLETED)

        listed = manager.list_jobs(state=JobState.COMPLETED, limit=10)
        older_page = manager.list_jobs(
            state=JobState.COMPLETED, limit=1, before=listed[0].id
        )
        all_jobs = manager.list_jobs(limit=10)

        assert [record.id for record in listed] == completed[-2:][::-1]
        assert [record.id for record in older_page] == [listed[1].id]
        assert active.id in {record.id for record in all_jobs}
        assert len(listed) == 2
        assert manager.get(active.id).state is JobState.RUNNING
    finally:
        manager.shutdown()


def test_worker_structured_error_is_preserved(tmp_path: Path) -> None:
    script = r"""
import json, sys
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.error", "error": {
    "type": "WorkflowFailureError", "message": "Render failed",
    "category": "render", "stage": "render", "package": "voicerender",
    "code": "render_failed", "details": {"retryable": False}
}}), flush=True)
sys.exit(1)
"""
    manager = _manager(script)
    try:
        submitted = manager.submit(_request(tmp_path))
        record = _wait_for_state(manager, submitted.id, JobState.FAILED)

        assert record.error is not None
        assert record.error.type == "WorkflowFailureError"
        assert record.error.category == "render"
        assert record.error.stage == "render"
        assert record.error.details == {"retryable": False}
        assert record.result is None
    finally:
        manager.shutdown()


def test_malformed_stdout_fails_job_with_a_structured_protocol_error(
    tmp_path: Path,
) -> None:
    script = "import sys; sys.stdin.read(); print('not-json', flush=True)"
    manager = _manager(script)
    try:
        submitted = manager.submit(_request(tmp_path))
        record = _wait_for_state(manager, submitted.id, JobState.FAILED)

        assert record.error is not None
        assert record.error.type == "WorkerProtocolError"
        assert record.error.code == "worker_protocol_error"
        assert "not-json" not in record.error.message
    finally:
        manager.shutdown()


def test_cancel_terminates_running_worker_and_queued_jobs_do_not_start(
    tmp_path: Path,
) -> None:
    script = r"""
import json, sys, time
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.state", "state": "running"}), flush=True)
time.sleep(30)
"""
    manager = _manager(script)
    try:
        running = manager.submit(_request(tmp_path))
        _wait_for_state(manager, running.id, JobState.RUNNING)
        assert manager.active_job().id == running.id
        queued = manager.submit(_request(tmp_path))
        queued_record = manager.cancel(queued.id)
        running_record = manager.cancel(running.id)

        assert queued_record.state is JobState.CANCELLED
        assert running_record.state in {JobState.RUNNING, JobState.CANCELLED}
        cancelled = _wait_for_state(manager, running.id, JobState.CANCELLED)
        assert cancelled.finished_at is not None
        assert manager.get(queued.id).started_at is None
        assert manager.get(running.id).state is JobState.CANCELLED
        assert manager.active_job() is None
    finally:
        manager.shutdown()


def test_shutdown_cancels_active_worker_and_preserves_server_process(
    tmp_path: Path,
) -> None:
    script = r"""
import json, sys, time
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.state", "state": "running"}), flush=True)
time.sleep(30)
"""
    manager = _manager(script)
    submitted = manager.submit(_request(tmp_path))
    _wait_for_state(manager, submitted.id, JobState.RUNNING)

    manager.shutdown()

    assert manager.get(submitted.id).state is JobState.CANCELLED
    assert manager._scheduler.is_alive() is False


def test_queued_jobs_resume_in_fifo_order_after_restart(tmp_path: Path) -> None:
    database = tmp_path / "jobs.sqlite3"
    blocking_worker = r"""
import json, sys, time
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.state", "state": "running"}), flush=True)
time.sleep(30)
"""
    first_manager = JobManager(
        cancel_grace_seconds=0.2,
        worker_command=(sys.executable, "-u", "-c", blocking_worker),
        store=SqliteJobStore(database),
    )
    running = first_manager.submit(_request(tmp_path / "running.epub"))
    _wait_for_state(first_manager, running.id, JobState.RUNNING)
    queued_first = first_manager.submit(
        AudiobookRequest(source=tmp_path / "first.epub")
    )
    queued_second = first_manager.submit(
        AudiobookRequest(source=tmp_path / "second.epub")
    )
    first_manager.shutdown()

    assert first_manager.get(queued_first.id).state is JobState.QUEUED
    assert first_manager.get(queued_second.id).state is JobState.QUEUED

    order_file = tmp_path / "worker-order.txt"
    success_worker = f"""
import json, sys
from pathlib import Path
payload = json.loads(sys.stdin.read())
with open({str(order_file)!r}, "a", encoding="utf-8") as output_file:
    output_file.write(Path(payload["request"]["source"]).name + "\\n")
project = "/projects/recovered"
output = "/projects/recovered.m4b"
for message in [
    {{"type": "job.state", "state": "preparing"}},
    {{"type": "job.prepared", "project": project, "output": output}},
    {{"type": "job.state", "state": "running"}},
    {{"type": "job.result", "result": {{
        "output": output, "workspace": project, "workspace_mode": "modern",
        "executed_stages": [], "reused_stages": [], "warnings": [], "variant": None
    }}}}
]:
    print(json.dumps(message), flush=True)
"""
    restarted = JobManager(
        worker_command=(sys.executable, "-u", "-c", success_worker),
        store=SqliteJobStore(database),
    )
    try:
        first_completed = _wait_for_state(
            restarted, queued_first.id, JobState.COMPLETED
        )
        assert first_completed.state is JobState.COMPLETED
        second_completed = _wait_for_state(
            restarted, queued_second.id, JobState.COMPLETED
        )
        assert second_completed.state is JobState.COMPLETED
        assert order_file.read_text(encoding="utf-8").splitlines() == [
            "first.epub",
            "second.epub",
        ]
    finally:
        restarted.shutdown()


def test_interrupted_job_recovers_as_retryable_failure_and_retry_keeps_request(
    tmp_path: Path,
) -> None:
    database = tmp_path / "jobs.sqlite3"
    source = tmp_path / "book.epub"
    source.write_text("source", encoding="utf-8")
    project = tmp_path / "book.ttsforge"
    project.mkdir()
    failing_worker = r"""
import json, sys
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.error", "error": {
    "type": "WorkflowFailureError", "message": "Failed before render",
    "category": "preflight", "code": "preflight_failed"
}}), flush=True)
sys.exit(1)
"""
    original_manager = JobManager(
        worker_command=(sys.executable, "-u", "-c", failing_worker),
        store=SqliteJobStore(database),
    )
    original = original_manager.submit(
        AudiobookRequest(source=source, project=project),
        InputOverrides(frozenset({"source", "voice"})),
        narration_id="narration-1",
    )
    _wait_for_state(original_manager, original.id, JobState.FAILED)
    original_manager.shutdown()

    store = SqliteJobStore(database)
    saved = store.get_job(original.id)
    assert saved is not None
    store.update_job(
        replace(
            saved,
            state=JobState.RUNNING.value,
            finished_at=None,
            error_json=None,
            cancellation_requested=False,
        )
    )
    store.close()

    payload_file = tmp_path / "retry-payload.json"
    retry_worker = f"""
import json, sys
from pathlib import Path
payload = json.loads(sys.stdin.read())
Path({str(payload_file)!r}).write_text(json.dumps(payload), encoding="utf-8")
project = {str(project)!r}
output = {str(tmp_path / "book.m4b")!r}
for message in [
    {{"type": "job.state", "state": "preparing"}},
    {{"type": "job.prepared", "project": project, "output": output}},
    {{"type": "job.state", "state": "running"}},
    {{"type": "job.result", "result": {{
        "output": output, "workspace": project, "workspace_mode": "modern",
        "executed_stages": [], "reused_stages": [], "warnings": [], "variant": None
    }}}}
]:
    print(json.dumps(message), flush=True)
"""
    recovered_manager = JobManager(
        worker_command=(sys.executable, "-u", "-c", retry_worker),
        store=SqliteJobStore(database),
    )
    try:
        recovered = recovered_manager.get(original.id)
        assert recovered.state is JobState.FAILED
        assert recovered.error is not None
        assert recovered.error.code == "job_interrupted_by_restart"
        assert recovered.error.details == {"recoverable": True, "retryable": True}

        retried = recovered_manager.retry(original.id)
        assert retried.id != original.id
        assert retried.retry_of == original.id
        assert retried.narration_id == "narration-1"
        completed = _wait_for_state(recovered_manager, retried.id, JobState.COMPLETED)
        assert completed.retry_of == original.id

        payload = json.loads(payload_file.read_text(encoding="utf-8"))
        assert payload["request"]["source"] == source.as_posix()
        assert payload["request"]["project"] == project.as_posix()
        assert payload["explicit_fields"] == ["source", "voice"]
    finally:
        recovered_manager.shutdown()


def test_interrupted_document_job_retries_from_persisted_request(
    tmp_path: Path,
) -> None:
    database = tmp_path / "document-jobs.sqlite3"
    source = tmp_path / "source.ssmd"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "render.mp3"
    source.write_text(':::{voice="narrator"}\nText.\n:::\n', encoding="utf-8")
    profile.write_text("profile\n", encoding="utf-8")
    request = DocumentPreflightRequest(
        source=str(source),
        profile=str(profile),
        language="en-US",
        output=str(output),
        format="mp3",
        variant="cast-a",
    )
    blocking_worker = r"""
import json, sys, time
json.loads(sys.stdin.read())
print(json.dumps({"type": "job.state", "state": "running"}), flush=True)
time.sleep(30)
"""
    original_manager = JobManager(
        cancel_grace_seconds=0.1,
        worker_command=(sys.executable, "-u", "-c", blocking_worker),
        store=SqliteJobStore(database),
    )
    original = original_manager.submit_document(request)
    _wait_for_state(original_manager, original.id, JobState.RUNNING)
    original_manager.shutdown()

    store = SqliteJobStore(database)
    saved = store.get_job(original.id)
    assert saved is not None
    assert saved.kind == "document"
    store.update_job(
        replace(
            saved,
            state=JobState.RUNNING.value,
            finished_at=None,
            error_json=None,
            cancellation_requested=False,
        )
    )
    store.close()

    payload_file = tmp_path / "document-retry.json"
    retry_worker = f"""
import json, sys
from pathlib import Path
payload = json.loads(sys.stdin.read())
Path({str(payload_file)!r}).write_text(json.dumps(payload), encoding="utf-8")
request = payload["request"]
for message in [
    {{"type": "job.state", "state": "preparing"}},
    {{"type": "job.prepared", "kind": "document", "project": None,
      "workspace": None, "output": request["output"]}},
    {{"type": "job.state", "state": "running"}},
    {{"type": "job.result", "kind": "document", "result": {{
      "output": request["output"], "workspace": None,
      "workspace_mode": "temporary", "variant": "cast-a",
      "executed_stages": ["render", "export"],
      "reused_stages": ["convert"], "warnings": []
    }}}}
]:
    print(json.dumps(message), flush=True)
"""
    recovered_manager = JobManager(
        worker_command=(sys.executable, "-u", "-c", retry_worker),
        store=SqliteJobStore(database),
    )
    try:
        recovered = recovered_manager.get(original.id)
        assert recovered.kind == "document"
        assert recovered.state is JobState.FAILED
        assert recovered.error is not None
        assert recovered.error.code == "job_interrupted_by_restart"

        source.unlink()
        with pytest.raises(InputValidationError, match="document source"):
            recovered_manager.retry(original.id)
        source.write_text(':::{voice="narrator"}\nText.\n:::\n', encoding="utf-8")

        retried = recovered_manager.retry(original.id)
        assert retried.kind == "document"
        assert retried.retry_of == original.id
        completed = _wait_for_state(recovered_manager, retried.id, JobState.COMPLETED)
        assert completed.kind == "document"
        assert completed.retry_of == original.id
        assert isinstance(completed.result, dict)
        assert completed.result["output"] == str(output)
        payload = json.loads(payload_file.read_text(encoding="utf-8"))
        assert payload["kind"] == "document"
        assert payload["request"]["source"] == str(source)
        assert payload["request"]["profile"] == str(profile)
    finally:
        recovered_manager.shutdown()


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows cannot deliver SIGTERM cooperatively"
)
def test_document_cancellation_uses_worker_signal_and_readio_token(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.ssmd"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "render.mp3"
    source.write_text("Text.\n", encoding="utf-8")
    profile.write_text("profile\n", encoding="utf-8")
    request = DocumentPreflightRequest(
        source=str(source),
        profile=str(profile),
        output=str(output),
    )
    worker = r"""
import json, signal, sys, time
from types import SimpleNamespace
import readio.api as readio_api
from ttsforge.server.worker import run_worker
class FakeReadio:
    def inspect(self, request):
        return SimpleNamespace(workspace=None, output=request.output)
    def render(self, request, *, on_progress, cancellation):
        while not cancellation.cancelled:
            time.sleep(0.01)
        cancellation.raise_if_cancelled()
cancellation = readio_api.CancellationToken()
signal.signal(signal.SIGTERM, lambda *_: cancellation.cancel())
run_worker(
    sys.stdin.read(), sys.stdout, sys.stderr,
    service_factory=lambda: SimpleNamespace(readio=FakeReadio()),
    cancellation=cancellation,
)
"""
    manager = JobManager(
        cancel_grace_seconds=1.0,
        worker_command=(sys.executable, "-u", "-c", worker),
        store=SqliteJobStore(tmp_path / "cancel.sqlite3"),
    )
    try:
        submitted = manager.submit_document(request)
        _wait_for_state(manager, submitted.id, JobState.RUNNING)
        cancelled = manager.cancel(submitted.id)

        assert cancelled.state is JobState.CANCELLED
        assert cancelled.kind == "document"
        assert cancelled.error is not None
        assert manager.get(submitted.id).state is JobState.CANCELLED
    finally:
        manager.shutdown()
