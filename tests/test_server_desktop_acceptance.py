from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import readio.api as readio_api
from fastapi.testclient import TestClient
from voicerender import renderprofile
from voicerender.engines.base import EngineSelection, RenderProfileFragment

from ttsforge.server.app import create_app
from ttsforge.server.jobs import JobManager

_AUTH = {"Authorization": "Bearer desktop-acceptance-token"}
_FIXTURES = Path(__file__).parent / "fixtures"
_SOURCE = _FIXTURES / "desktop_acceptance.ssmd.md"
_SPEECH_PROFILE = _FIXTURES / "desktop_acceptance.speech.toml"


def _wait_for_completion(client: TestClient, job_id: str) -> dict[str, object]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/jobs/{job_id}", headers=_AUTH)
        payload = response.json()
        if payload["state"] in {"completed", "failed", "cancelled"}:
            if payload["state"] != "completed":
                raise AssertionError(f"Document job failed: {payload}")
            return payload
        time.sleep(0.01)
    raise AssertionError("Document job did not complete.")


def _readio_worker() -> str:
    return r"""
import json, sys
from pathlib import Path
from types import SimpleNamespace
import readio.api as readio_api
import readio.render_workflow as workflow
from ttsforge.server.worker import run_worker

def fixture_render(service, request, *, dry_run=False, on_progress=None,
                   cancellation=None, include_report=False):
    source_text = request.source.read_text(encoding="utf-8")
    assert 'pitch="high"' in source_text
    assert 'rate="slow"' in source_text
    assert 'volume="loud"' in source_text
    assert "...600ms" in source_text
    plan = service.inspect(request)
    on_progress(readio_api.WorkflowEvent(
        stage="render", kind="stage.progress", current=1, total=1,
        details={"authored_prosody_preserved": True},
    ))
    return readio_api.RenderResult(
        output=plan.output,
        workspace=plan.workspace,
        workspace_mode=plan.workspace_mode,
        variant=request.variant or plan.variant or "cast-a",
        executed_stages=("render", "export"),
        reused_stages=(),
        warnings=(),
    )

workflow.render_workflow = fixture_render
services = SimpleNamespace(readio=readio_api.Readio())
run_worker(
    sys.stdin.read(), sys.stdout, sys.stderr,
    service_factory=lambda: services,
)
"""


def test_desktop_fixture_exercises_readio_roles_inventory_preflight_and_job(
    tmp_path: Path,
    monkeypatch,
) -> None:
    def resolve_fixture_binding(request):
        selection = EngineSelection(
            engine=request.engine,
            target_id=request.target_id,
            language=request.language,
            voice=request.voice,
            options=request.options,
        )
        fragment = RenderProfileFragment(
            binding={
                "renderer": request.engine,
                "target_id": request.target_id,
                "voice": request.voice,
                "options": dict(request.options),
            },
            token_fields=("span", "pos", "tag"),
            frontend="pykokoro",
            pronunciation="pykokoro.ipa",
        )
        return selection, fragment

    monkeypatch.setattr(renderprofile, "_resolve_fragment", resolve_fixture_binding)
    original_source = _SOURCE.read_bytes()
    source_fingerprint = hashlib.sha256(original_source).hexdigest()
    readio = readio_api.Readio()
    profile_path = tmp_path / "desktop-cast.renderprofile.toml"
    cast = readio.create_document_profile(
        _SOURCE,
        engine="kokoro",
        target="v1.0",
        language="en-US",
        voices={
            "narrator": "af_heart",
            "host": "af_bella",
            "guest": "af_nicole",
        },
        output=profile_path,
    )
    assert set(cast.roles) == {"narrator", "host", "guest"}
    assert cast.roles["narrator"].binding["voice"] == "af_heart"
    assert cast.roles["host"].binding["voice"] == "af_bella"
    assert cast.roles["guest"].binding["voice"] == "af_nicole"

    manager = JobManager(
        cancel_grace_seconds=0.2,
        worker_command=(sys.executable, "-u", "-c", _readio_worker()),
    )
    app = create_app(
        token="desktop-acceptance-token",
        state_dir=tmp_path / "state",
        services=SimpleNamespace(
            audiobook=None,
            catalog=None,
            conversion=None,
            resources=None,
            readio=readio,
        ),
        job_manager=manager,
        readio=readio,
    )
    output = tmp_path / "desktop-acceptance.mp3"
    request = {
        "source": str(_SOURCE),
        "profile": str(profile_path),
        "language": "en-US",
        "output": str(output),
        "format": "mp3",
        "variant": "cast-a",
    }

    with TestClient(app) as client:
        requirements = client.post(
            "/api/v1/documents/voice-requirements",
            headers=_AUTH,
            json={"path": str(_SOURCE)},
        )
        assert requirements.status_code == 200, requirements.text
        roles = {role["name"]: role["blocks"] for role in requirements.json()["roles"]}
        assert roles == {"narrator": 1, "host": 3, "guest": 2}
        assert requirements.json()["default_role_candidate"] == "narrator"

        speech_profile = client.post(
            "/api/v1/profiles/speech/inspect",
            headers=_AUTH,
            json={"path": str(_SPEECH_PROFILE)},
        )
        assert speech_profile.status_code == 200, speech_profile.text
        assert speech_profile.json()["effective_replacements"]["ART"] == "art"
        assert speech_profile.json()["effective_replacements"]["ART's"] == "art's"

        inventory = client.post(
            "/api/v1/profiles/speech/inventory",
            headers=_AUTH,
            json={
                "source": str(_SOURCE),
                "speech_profile": str(_SPEECH_PROFILE),
                "spacy": "off",
                "max_contexts": 2,
            },
        )
        assert inventory.status_code == 200, inventory.text
        candidates = {item["surface"]: item for item in inventory.json()["candidates"]}
        assert candidates["ART"]["profile_shadowed"] is True
        assert candidates["ART"]["existing_spoken_forms"] == ["A R T"]
        assert candidates["B-E"]["profile_replacement"] == "B E"
        assert all(len(item["occurrences"]) <= 2 for item in candidates.values())

        preflight = client.post(
            "/api/v1/documents/preflight", headers=_AUTH, json=request
        )
        assert preflight.status_code == 200, preflight.text
        assert preflight.json()["executable"] is True
        assert preflight.json()["workspace_mode"] == "temporary"
        assert Path(preflight.json()["output"]) == output

        created = client.post(
            "/api/v1/document-jobs",
            headers=_AUTH,
            json={"request": request},
        )
        assert created.status_code == 202, created.text
        completed = _wait_for_completion(client, created.json()["id"])
        assert completed["kind"] == "document"
        assert Path(completed["result"]["output"]) == output
        assert completed["result"]["variant"] == "cast-a"
        assert completed["progress"]["details"] == {"authored_prosody_preserved": True}

    assert hashlib.sha256(_SOURCE.read_bytes()).hexdigest() == source_fingerprint
