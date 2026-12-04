from __future__ import annotations

import importlib.metadata
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace

import pytest
import readio.api as readio_api
import readio.render_workflow as readio_workflow
from fastapi.testclient import TestClient

import ttsforge.server.routers.documents as document_routes
from ttsforge.server.app import create_app


def _client(tmp_path: Path, readio: object) -> TestClient:
    services = SimpleNamespace(audiobook=None, catalog=None, conversion=None)
    app = create_app(
        token="document-token",
        state_dir=tmp_path / "state",
        services=services,
        readio=readio,
    )
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer document-token"}


@pytest.mark.parametrize(
    ("suffix", "content"),
    (
        (".txt", "A plain text document.\n"),
        (".md", "# A document\n\nMarkdown text.\n"),
        (".ssmd", '---\nssmd_version: "0.9"\n---\nSSMD text.\n'),
    ),
)
def test_document_inspection_supports_text_markdown_and_ssmd(
    tmp_path: Path,
    suffix: str,
    content: str,
) -> None:
    source = tmp_path / f"document{suffix}"
    source.write_text(content, encoding="utf-8")
    client = _client(tmp_path, readio_api.Readio())

    response = client.post(
        "/api/v1/documents/inspect",
        headers=_headers(),
        json={"path": str(source)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == str(source.resolve())
    assert payload["kind"] == "document"
    assert isinstance(payload["metadata"], dict)
    assert isinstance(payload["chapters"], list)
    assert payload["capabilities"] == {
        "chapter_selection": False,
        "persistent_workspace": True,
        "default_output_format": "mp3",
    }
    assert set(payload["adapters"]) == {"pdf", "docx"}


def test_document_voice_requirements_delegate_multi_role_ssmd_inspection(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cast.ssmd.md"
    source.write_text(
        """:::{voice="host"}
First host block.
:::
:::{voice="narrator"}
Narration.
:::
:::{voice="guest"}
Guest.
:::
:::{voice="host"}
Second host block.
:::
""",
        encoding="utf-8",
    )
    client = _client(tmp_path, readio_api.Readio())

    response = client.post(
        "/api/v1/documents/voice-requirements",
        headers=_headers(),
        json={"path": str(source)},
    )

    assert response.status_code == 200
    assert response.json() == {
        "source": str(source.resolve()),
        "roles": [
            {"name": "narrator", "blocks": 1},
            {"name": "host", "blocks": 2},
            {"name": "guest", "blocks": 1},
        ],
        "default_role_candidate": "narrator",
        "uses_default_role": False,
        "implicit_blocks": 0,
    }


def test_voice_requirements_reject_non_ssmd_sources_as_input_errors(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.txt"
    source.write_text("Plain text.\n", encoding="utf-8")
    client = _client(tmp_path, readio_api.Readio())

    response = client.post(
        "/api/v1/documents/voice-requirements",
        headers=_headers(),
        json={"path": str(source)},
    )

    assert response.status_code == 400
    assert response.json()["error"]["message"]


class _BookReadio:
    def inspect_source(self, source: Path) -> object:
        return SimpleNamespace(source=source, kind="book", metadata={}, chapters=())

    def source_capabilities(self, source: Path) -> object:
        return SimpleNamespace(source=self.inspect_source(source))


@pytest.mark.parametrize(
    "endpoint",
    ("/api/v1/documents/inspect", "/api/v1/documents/voice-requirements"),
)
def test_document_routes_reject_books_with_audiobook_guidance(
    tmp_path: Path,
    endpoint: str,
) -> None:
    source = tmp_path / "book.epub"
    source.write_bytes(b"not parsed by this test")
    client = _client(tmp_path, _BookReadio())

    response = client.post(
        endpoint,
        headers=_headers(),
        json={"path": str(source)},
    )

    assert response.status_code == 400
    assert "audiobook workflow" in response.json()["error"]["message"]


def test_document_routes_require_auth_and_strict_requests(tmp_path: Path) -> None:
    source = tmp_path / "document.txt"
    source.write_text("Text.\n", encoding="utf-8")
    client = _client(tmp_path, readio_api.Readio())

    unauthorized = client.post("/api/v1/documents/inspect", json={"path": str(source)})
    invalid = client.post(
        "/api/v1/documents/inspect",
        headers=_headers(),
        json={"path": str(source), "unexpected": True},
    )

    assert unauthorized.status_code == 401
    assert invalid.status_code == 400


def test_document_inspection_rejects_missing_sources(tmp_path: Path) -> None:
    client = _client(tmp_path, readio_api.Readio())

    response = client.post(
        "/api/v1/documents/inspect",
        headers=_headers(),
        json={"path": str(tmp_path / "missing.txt")},
    )

    assert response.status_code == 400
    assert "readable file" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    ("suffix", "distribution", "extra"),
    ((".pdf", "pypdf", "pdf"), (".docx", "python-docx", "docx")),
)
def test_optional_document_adapters_are_used_or_reported_missing(
    tmp_path: Path,
    suffix: str,
    distribution: str,
    extra: str,
) -> None:
    source = tmp_path / f"document{suffix}"
    client = _client(tmp_path, readio_api.Readio())
    try:
        adapter_version = importlib.metadata.version(distribution)
    except PackageNotFoundError:
        source.write_bytes(b"not parsed without the optional adapter")
        response = client.post(
            "/api/v1/documents/inspect",
            headers=_headers(),
            json={"path": str(source)},
        )
        assert response.status_code == 422
        assert f"ssmdconvert[{extra}]" in response.json()["error"]["message"]
        return

    if suffix == ".pdf":
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        with source.open("wb") as stream:
            writer.write(stream)
    else:
        from docx import Document

        document = Document()
        document.add_paragraph("DOCX document")
        document.save(source)

    response = client.post(
        "/api/v1/documents/inspect",
        headers=_headers(),
        json={"path": str(source)},
    )

    assert response.status_code == 200
    payload = response.json()
    adapter = payload["adapters"]["pdf" if suffix == ".pdf" else "docx"]
    assert adapter["available"] is True
    assert adapter["version"] == adapter_version


def test_optional_pdf_and_docx_adapters_are_reported_from_installed_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def package_version(package: str) -> str:
        if package == "pypdf":
            return "5.4.0"
        raise PackageNotFoundError(package)

    monkeypatch.setattr(document_routes.importlib.metadata, "version", package_version)

    adapters = document_routes._document_adapters()

    assert adapters["pdf"] == {
        "package": "pypdf",
        "available": True,
        "version": "5.4.0",
        "reason": None,
    }
    assert adapters["docx"] == {
        "package": "python-docx",
        "available": False,
        "version": None,
        "reason": "Optional document adapter package is not installed.",
    }


def test_document_routes_have_typed_authenticated_openapi_operations(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path, readio_api.Readio())
    schema = client.get("/openapi.json").json()

    inspect = schema["paths"]["/api/v1/documents/inspect"]["post"]
    voice_requirements = schema["paths"]["/api/v1/documents/voice-requirements"]["post"]

    assert inspect["security"] == [{"HTTPBearer": []}]
    inspect_response = inspect["responses"]["200"]["content"]["application/json"]
    assert inspect_response["schema"]["$ref"].endswith(
        "/DocumentInspectionResponseModel"
    )
    assert voice_requirements["security"] == [{"HTTPBearer": []}]
    voice_response = voice_requirements["responses"]["200"]["content"][
        "application/json"
    ]
    assert voice_response["schema"]["$ref"].endswith(
        "/DocumentVoiceRequirementsResponseModel"
    )


class _RecordingReadio(readio_api.Readio):
    def __init__(self) -> None:
        self.requests: list[readio_api.RenderRequest] = []

    def inspect(self, request: readio_api.RenderRequest) -> readio_api.WorkflowPlan:
        self.requests.append(request)
        return super().inspect(request)


def test_document_preflight_delegates_collision_and_workspace_planning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        readio_workflow,
        "inspect_source",
        lambda source: SimpleNamespace(source=source, kind="document"),
    )
    monkeypatch.setattr(
        readio_workflow,
        "load_render_profile",
        lambda _profile: object(),
    )
    monkeypatch.setattr(
        readio_workflow,
        "supported_formats",
        lambda: {"mp3": SimpleNamespace(extension=".mp3")},
    )
    source = tmp_path / "document.md"
    source.write_text("Source document.\n", encoding="utf-8")
    profile = tmp_path / "voice.renderprofile.toml"
    profile.write_text("profile\n", encoding="utf-8")
    output = tmp_path / "render.mp3"
    bundle = tmp_path / "workspace.ssmd-bundle"
    original_output = b"existing user audio"
    readio = _RecordingReadio()
    client = _client(tmp_path, readio)
    request = {
        "source": str(source),
        "profile": str(profile),
        "language": "en-US",
        "variant": "cast-a",
        "output": str(output),
        "format": "mp3",
        "bitrate": 192,
        "sample_rate": 48000,
        "channels": 2,
        "rebuild_from": "compile",
    }

    temporary = client.post(
        "/api/v1/documents/preflight",
        headers=_headers(),
        json=request,
    )
    output.write_bytes(original_output)
    collision = client.post(
        "/api/v1/documents/preflight",
        headers=_headers(),
        json=request,
    )
    persistent = client.post(
        "/api/v1/documents/preflight",
        headers=_headers(),
        json={**request, "bundle": str(bundle), "replace_output": True},
    )

    assert temporary.status_code == 200
    temporary_plan = temporary.json()
    assert temporary_plan["executable"] is True
    assert temporary_plan["workspace_mode"] == "temporary"
    temporary_workspace = Path(temporary_plan["workspace"])
    assert not temporary_workspace.exists()
    assert collision.status_code == 200
    collision_plan = collision.json()
    assert collision_plan["executable"] is False
    assert collision_plan["steps"][-1]["action"] == "blocked"
    assert collision_plan["steps"][-1]["reason_code"] == "output_replacement_required"
    assert persistent.status_code == 200, persistent.text
    persistent_plan = persistent.json()
    assert persistent_plan["executable"] is True
    assert persistent_plan["workspace_mode"] == "persistent"
    assert Path(persistent_plan["workspace"]) == bundle
    assert persistent_plan["steps"][-1]["action"] == "replace"
    assert len(readio.requests) == 3
    captured = readio.requests[0]
    assert captured.source == source
    assert captured.profile == profile
    assert captured.language == "en-US"
    assert captured.variant == "cast-a"
    assert captured.output == output
    assert captured.format == "mp3"
    assert captured.bitrate == 192
    assert captured.sample_rate == 48000
    assert captured.channels == 2
    assert captured.rebuild_from == "compile"
    assert readio.requests[1].replace_output is False
    assert readio.requests[2].replace_output is True
    assert output.read_bytes() == original_output
    assert not bundle.exists()


def test_document_preflight_requires_auth_and_has_typed_openapi_response(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path, readio_api.Readio())
    schema = client.get("/openapi.json").json()
    operation = schema["paths"]["/api/v1/documents/preflight"]["post"]

    assert operation["security"] == [{"HTTPBearer": []}]
    assert operation["requestBody"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/DocumentPreflightRequest")
    assert operation["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/DocumentWorkflowPlanResponseModel")
    unauthorized = client.post("/api/v1/documents/preflight", json={})
    assert unauthorized.status_code == 401
