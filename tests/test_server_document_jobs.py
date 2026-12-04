from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import readio.api as readio_api
from fastapi.testclient import TestClient

from ttsforge.server.app import create_app
from ttsforge.server.jobs import JobManager

_AUTH = {"Authorization": "Bearer document-job-token"}
_FIXTURE = Path(__file__).parent / "fixtures" / "studio_job_contract.json"


class FakeReadio:
    def __init__(self) -> None:
        self.requests: list[readio_api.RenderRequest] = []

    def inspect(self, request: readio_api.RenderRequest) -> object:
        self.requests.append(request)
        output = request.output or request.source.with_suffix(".mp3")
        return SimpleNamespace(
            executable=not output.exists() or request.replace_output,
            output=output,
            workspace=Path(request.bundle) if request.bundle is not None else None,
        )


def _app(
    tmp_path: Path,
    worker: str,
    *,
    readio: FakeReadio | None = None,
) -> tuple[object, JobManager, FakeReadio]:
    backend = readio or FakeReadio()
    manager = JobManager(
        cancel_grace_seconds=0.2,
        worker_command=(sys.executable, "-u", "-c", worker),
    )
    app = create_app(
        token="document-job-token",
        state_dir=tmp_path / "state",
        services=SimpleNamespace(
            audiobook=None,
            catalog=None,
            conversion=None,
            resources=None,
            readio=backend,
        ),
        job_manager=manager,
        readio=backend,
    )
    return app, manager, backend


def _document_request(
    source: Path,
    profile: Path,
    *,
    output: Path | None = None,
    bundle: Path | None = None,
    replace_output: bool = False,
) -> dict[str, object]:
    request: dict[str, object] = {
        "source": str(source),
        "profile": str(profile),
        "language": "en-US",
        "format": "mp3",
        "variant": "cast-a",
        "replace_output": replace_output,
    }
    if output is not None:
        request["output"] = str(output)
    if bundle is not None:
        request["bundle"] = str(bundle)
    return {"request": request}


def _wait_for_state(client: TestClient, job_id: str, state: str) -> dict[str, object]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/jobs/{job_id}", headers=_AUTH)
        payload = response.json()
        if payload["state"] == state:
            return payload
        if payload["state"] in {"failed", "cancelled"}:
            break
        time.sleep(0.01)
    raise AssertionError(f"Job did not reach {state}.")


def _success_worker() -> str:
    return r"""
import json, sys
from pathlib import Path
payload = json.loads(sys.stdin.read())
request = payload["request"]
if payload["kind"] == "document":
    workspace = request.get("bundle")
    mode = "persistent" if workspace else "temporary"
    output = request["output"]
    result = {
        "output": output, "workspace": workspace, "workspace_mode": mode,
        "executed_stages": ["render", "export"], "reused_stages": ["convert"],
        "warnings": [], "variant": request["variant"] or "cast-a",
    }
    prepared = {
        "type": "job.prepared", "kind": "document", "project": None,
        "workspace": workspace, "output": output,
    }
else:
    project = request.get("project") or str(
        Path(request["source"]).with_suffix(".ttsforge")
    )
    output = request.get("output") or str(Path(request["source"]).with_suffix(".m4b"))
    result = {
        "output": output, "workspace": project, "workspace_mode": "modern",
        "executed_stages": ["render", "export"], "reused_stages": [],
        "warnings": [], "variant": None,
    }
    prepared = {"type": "job.prepared", "project": project, "output": output}
for message in [
    prepared,
    {"type": "job.state", "state": "running"},
    {"type": "workflow.event", "event": {
        "stage": "render", "kind": "stage.progress", "package": "readio",
        "selector": None, "current": 1, "total": 2, "elapsed_seconds": 0.1,
        "details": {"block": 1},
    }},
    {"type": "job.result", "kind": payload["kind"], "result": result},
]:
    print(json.dumps(message), flush=True)
"""


def test_document_job_api_unifies_tagged_responses_and_checks_output_collision(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.ssmd"
    profile = tmp_path / "voice.renderprofile.toml"
    bundle = tmp_path / "document.ssmd-bundle"
    output = tmp_path / "document.mp3"
    collision = tmp_path / "existing.mp3"
    source.write_text("Text.\n", encoding="utf-8")
    profile.write_text("profile\n", encoding="utf-8")
    collision.write_bytes(b"keep")
    app, manager, _ = _app(tmp_path, _success_worker())

    with TestClient(app) as client:
        unauthorized = client.post(
            "/api/v1/document-jobs",
            json=_document_request(source, profile),
        )
        assert unauthorized.status_code == 401

        schema = client.get("/openapi.json").json()
        operation = schema["paths"]["/api/v1/document-jobs"]["post"]
        assert operation["security"] == [{"HTTPBearer": []}]
        request_schema = operation["requestBody"]["content"]["application/json"][
            "schema"
        ]
        assert request_schema["$ref"].endswith("/DocumentJobSubmissionModel")

        rejected = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile, output=collision),
        )
        assert rejected.status_code == 409
        assert not manager._jobs
        assert collision.read_bytes() == b"keep"
        missing_parent = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(
                source, profile, output=tmp_path / "missing" / "nested.mp3"
            ),
        )
        assert missing_parent.status_code == 400
        protected_input = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile, output=source, replace_output=True),
        )
        assert protected_input.status_code == 400
        assert not manager._jobs

        created = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile, output=output, bundle=bundle),
        )
        assert created.status_code == 202, created.text
        document_id = created.json()["id"]
        document = _wait_for_state(client, document_id, "completed")
        assert document["kind"] == "document"
        assert document["project"] is None
        assert document["workspace"] == str(bundle)
        assert document["output"] == str(output)
        assert document["result"]["workspace_mode"] == "persistent"

        events = client.get(
            f"/api/v1/jobs/{document_id}/events?after=0", headers=_AUTH
        ).json()["events"]
        prepared = next(
            event["event"]
            for event in events
            if event["event"]["type"] == "job.prepared"
        )
        result = next(
            event["event"] for event in events if event["event"]["type"] == "job.result"
        )
        assert prepared["kind"] == "document"
        assert prepared["workspace"] == str(bundle)
        assert result["kind"] == "document"
        assert result["result"]["output"] == str(output)

        contract = json.loads(_FIXTURE.read_text(encoding="utf-8"))
        audiobook = contract["submission"]
        audiobook["request"]["source"] = str(tmp_path / "book.epub")
        audiobook_created = client.post("/api/v1/jobs", headers=_AUTH, json=audiobook)
        assert audiobook_created.status_code == 202
        audiobook_id = audiobook_created.json()["id"]
        assert _wait_for_state(client, audiobook_id, "completed")["kind"] == "audiobook"
        mixed = client.get("/api/v1/jobs", headers=_AUTH).json()["jobs"]
        assert [job["kind"] for job in mixed] == ["audiobook", "document"]


def test_document_jobs_claim_only_owned_imports_and_redirect_default_output(
    tmp_path: Path,
) -> None:
    app, manager, _ = _app(tmp_path, _success_worker())
    state = tmp_path / "state"
    imports = state / "imports"
    profile = tmp_path / "voice.renderprofile.toml"
    profile.write_text("profile\n", encoding="utf-8")

    with TestClient(app) as client:
        invalid_id = "not-a-uuid"
        invalid_dir = imports / invalid_id
        invalid_dir.mkdir(parents=True)
        invalid_source = invalid_dir / "unowned.ssmd"
        invalid_source.write_text("Text.\n", encoding="utf-8")
        rejected = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(invalid_source, profile),
        )
        assert rejected.status_code == 400
        assert not manager._jobs

        source_id = str(uuid.uuid4())
        directory = imports / source_id
        directory.mkdir()
        source = directory / "uploaded.md"
        source.write_text("Text.\n", encoding="utf-8")
        metadata = {
            "source_id": source_id,
            "filename": source.name,
            "created_at": "2026-03-01T00:00:00+00:00",
            "claimed": False,
            "last_used_at": None,
        }
        (directory / "source.json").write_text(json.dumps(metadata), encoding="utf-8")

        created = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile),
        )
        assert created.status_code == 202, created.text
        job_id = created.json()["id"]
        completed = _wait_for_state(client, job_id, "completed")
        expected_output = state / "outputs" / source_id / "uploaded.mp3"
        assert completed["output"] == str(expected_output)
        assert manager.get(job_id).request.output == str(expected_output)
        saved_metadata = json.loads((directory / "source.json").read_text())
        assert saved_metadata["claimed"] is True
        assert saved_metadata["last_used_at"] is not None


def test_document_job_retry_rechecks_collision_and_reuses_saved_request(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.md"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "document.mp3"
    marker = tmp_path / "failed-once"
    payload_file = tmp_path / "payloads.json"
    source.write_text("Text.\n", encoding="utf-8")
    profile.write_text("profile\n", encoding="utf-8")
    worker = f"""
import json, sys
from pathlib import Path
payload = json.loads(sys.stdin.read())
path = Path({str(payload_file)!r})
payloads = json.loads(path.read_text()) if path.exists() else []
payloads.append(payload)
path.write_text(json.dumps(payloads), encoding="utf-8")
marker = Path({str(marker)!r})
if not marker.exists():
    marker.write_text("failed")
    print(json.dumps({{"type": "job.error", "error": {{
        "type": "WorkflowFailureError", "message": "First render failed",
        "category": "render", "code": "render_failed"
    }}}}), flush=True)
    sys.exit(1)
request = payload["request"]
for message in [
    {{"type": "job.prepared", "kind": "document", "project": None,
      "workspace": request.get("bundle"), "output": request["output"]}},
    {{"type": "job.state", "state": "running"}},
    {{"type": "job.result", "kind": "document", "result": {{
      "output": request["output"], "workspace": request.get("bundle"),
      "workspace_mode": "persistent" if request.get("bundle") else "temporary",
      "executed_stages": ["render", "export"], "reused_stages": [],
      "warnings": [], "variant": request["variant"] or "cast-a"
    }}}}
]:
    print(json.dumps(message), flush=True)
"""
    app, _, _ = _app(tmp_path, worker)

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile, output=output),
        )
        assert created.status_code == 202, created.text
        original_id = created.json()["id"]
        assert _wait_for_state(client, original_id, "failed")["state"] == "failed"

        output.write_bytes(b"existing audio")
        collision = client.post(f"/api/v1/jobs/{original_id}/retry", headers=_AUTH)
        assert collision.status_code == 409
        assert output.read_bytes() == b"existing audio"
        output.unlink()

        retried = client.post(f"/api/v1/jobs/{original_id}/retry", headers=_AUTH)
        assert retried.status_code == 202, retried.text
        retry_id = retried.json()["id"]
        completed = _wait_for_state(client, retry_id, "completed")
        assert completed["kind"] == "document"
        assert completed["retry_of"] == original_id

    payloads = json.loads(payload_file.read_text(encoding="utf-8"))
    assert len(payloads) == 2
    assert payloads[0]["kind"] == payloads[1]["kind"] == "document"
    assert payloads[0]["request"] == payloads[1]["request"]


def test_document_job_cancel_endpoint_handles_active_document_job(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.md"
    profile = tmp_path / "voice.renderprofile.toml"
    output = tmp_path / "document.mp3"
    source.write_text("Text.\n", encoding="utf-8")
    profile.write_text("profile\n", encoding="utf-8")
    worker = r"""
import json, sys, time
payload = json.loads(sys.stdin.read())
request = payload["request"]
print(json.dumps({
    "type": "job.prepared", "kind": "document", "project": None,
    "workspace": request.get("bundle"), "output": request["output"]
}), flush=True)
print(json.dumps({"type": "job.state", "state": "running"}), flush=True)
time.sleep(30)
"""
    app, manager, _ = _app(tmp_path, worker)

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json=_document_request(source, profile, output=output),
        )
        assert created.status_code == 202
        job_id = created.json()["id"]
        _wait_for_state(client, job_id, "running")
        active = manager.active_job()
        assert active is not None and active.kind == "document"
        cancelled = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=_AUTH)
        assert cancelled.status_code == 200
        assert cancelled.json()["kind"] == "document"
        assert cancelled.json()["state"] == "cancelled"
        assert manager.get(job_id).state.value == "cancelled"
