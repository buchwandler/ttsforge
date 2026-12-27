from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ttsforge.application import AudiobookRequest, PronunciationSelection
from ttsforge.application.errors import InputValidationError
from ttsforge.server.app import _audiobook_request_view, create_app
from ttsforge.server.jobs import _request_data
from ttsforge.server.models import (
    AudiobookRequestModel,
    DocumentVoiceProfileCreateRequest,
    PronunciationSelectionModel,
    SpeechSynthesizeRequestModel,
)
from ttsforge.server.pronunciation_assets import PronunciationAssetStore
from ttsforge.server.requests import (
    application_request,
    pronunciation_selection,
    readio_document_profile_request,
    readio_speak_request,
)


class _Catalog:
    def list_lexicons(self, **kwargs: object) -> dict[str, object]:
        return {
            "engine": kwargs["engine"],
            "language": kwargs["language"],
            "target": kwargs["target"],
            "entries": [],
            "diagnostics": [],
            "catalog_available": True,
            "provenance": None,
        }

    def inspect_lexicon(self, selector: str, **kwargs: object) -> dict[str, object]:
        return {
            "selector": selector,
            "engine": kwargs["engine"],
            "path": "/private/server/catalog/path.g2lex",
            "valid": True,
            "diagnostics": ["Invalid lexicon at /private/server/catalog.g2lex"],
        }

    def inspect_lexicon_file(self, path: Path, *, engine: str) -> dict[str, object]:
        return {
            "engine": engine,
            "path": str(path),
            "valid": True,
            "compatible": True,
            "reason": None,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "logical_sha256": "a" * 64,
            "language": "en",
            "phoneme_encoding": "arpabet",
            "metadata": {"format": "g2lex"},
            "diagnostics": ["Inspected /private/server/uploaded.g2lex"],
        }

    def pronunciation_stack(
        self, binding: dict[str, object], *, language: str
    ) -> dict[str, object]:
        self.binding = binding
        self.language = language
        return self.stack


class _NarrationBackend:
    def __init__(self, request: AudiobookRequest) -> None:
        self.request = request

    def load_saved_setup(self, paths: object) -> AudiobookRequest:
        return self.request

    def list_variants(self, paths: object, *, source: Path | None = None) -> tuple[()]:
        return ()


def _client(
    state: Path,
    *,
    token: str = "pronunciation-token",
    max_upload_bytes: int = 1024,
) -> TestClient:
    app = create_app(
        token=token,
        state_dir=state,
        max_pronunciation_upload_bytes=max_upload_bytes,
        services=SimpleNamespace(audiobook=None, catalog=_Catalog(), conversion=None),
    )
    return TestClient(app)


def _upload(
    client: TestClient,
    content: bytes,
    *,
    filename: str = "dictionary.g2lex",
    token: str = "pronunciation-token",
) -> dict[str, object]:
    response = client.post(
        "/api/v1/catalog/g2lex-files?engine=test-engine",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_managed_upload_is_authenticated_sanitized_and_immutable(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    client = _client(state)
    content = b"word\tW ER D\n"

    denied = client.post(
        "/api/v1/catalog/g2lex-files?engine=test-engine",
        files={"file": ("dictionary.g2lex", content)},
    )
    assert denied.status_code == 401

    first = _upload(client, content, filename="../../private.g2lex")
    second = _upload(client, content, filename="../../private.g2lex")
    assert first["asset_id"] != second["asset_id"]
    assert first["filename"] == "private.g2lex"
    assert first["diagnostics"] == ["[server path omitted]"]

    asset_path = (
        state / "pronunciation-assets" / str(first["asset_id"]) / "dictionary.g2lex"
    )
    assert asset_path.read_bytes() == content
    assert (
        client.app.state.pronunciation_assets.get(str(first["asset_id"])).path
        == asset_path
    )

    inspect = client.get(
        f"/api/v1/catalog/g2lex-files/{first['asset_id']}/inspect",
        headers={"Authorization": "Bearer pronunciation-token"},
    )
    assert inspect.status_code == 200
    assert "path" not in inspect.json()
    assert str(state) not in inspect.text


def test_invalid_asset_diagnostics_do_not_expose_server_paths(tmp_path: Path) -> None:
    class InvalidCatalog(_Catalog):
        def inspect_lexicon_file(self, path: Path, *, engine: str) -> dict[str, object]:
            return {
                "engine": engine,
                "valid": False,
                "compatible": True,
                "reason": f"Invalid G2Lex at /private/server/{path.name}",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }

    app = create_app(
        token="pronunciation-token",
        state_dir=tmp_path / "state",
        services=SimpleNamespace(
            audiobook=None, catalog=InvalidCatalog(), conversion=None
        ),
    )
    response = TestClient(app).post(
        "/api/v1/catalog/g2lex-files?engine=test-engine",
        headers={"Authorization": "Bearer pronunciation-token"},
        files={"file": ("bad.g2lex", b"invalid")},
    )

    assert response.status_code == 400
    assert "[server path omitted]" in response.text
    assert "/private/server" not in response.text


def test_managed_asset_ownership_and_path_traversal_are_rejected(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    owner = _client(state, token="owner-token")
    upload = _upload(owner, b"word\tW ER D\n", token="owner-token")
    other = _client(state, token="other-token")

    response = other.get(
        f"/api/v1/catalog/g2lex-files/{upload['asset_id']}/inspect",
        headers={"Authorization": "Bearer other-token"},
    )
    assert response.status_code != 200
    assert str(state) not in response.text

    store = PronunciationAssetStore(state / "assets", owner="owner-token")
    with pytest.raises(InputValidationError, match="invalid or unavailable"):
        store.get("../../etc/passwd")


def test_upload_limit_is_stream_enforced_without_persisting_partial_assets(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    client = _client(state, max_upload_bytes=4)
    response = client.post(
        "/api/v1/catalog/g2lex-files?engine=test-engine",
        headers={"Authorization": "Bearer pronunciation-token"},
        files={"file": ("large.g2lex", b"12345")},
    )
    assert response.status_code == 413
    assert list((state / "pronunciation-assets").iterdir()) == []


def test_asset_replacement_uses_new_id_and_changed_bytes_fail_closed(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    client = _client(state)
    original = b"word\tW ER D\n"
    first = _upload(client, original)
    replacement = _upload(client, b"word\tW ER D\nchanged\tCH EY N JH D\n")
    assert first["asset_id"] != replacement["asset_id"]

    path = state / "pronunciation-assets" / str(first["asset_id"]) / "dictionary.g2lex"
    path.write_bytes(b"changed after upload")
    response = client.get(
        f"/api/v1/catalog/g2lex-files/{first['asset_id']}/inspect",
        headers={"Authorization": "Bearer pronunciation-token"},
    )
    assert response.status_code != 200
    assert str(path) not in response.text


def test_pronunciation_asset_ids_resolve_and_client_paths_are_rejected(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path / "state")
    uploaded = _upload(client, b"word\tW ER D\n")
    store = client.app.state.pronunciation_assets
    model = PronunciationSelectionModel(
        g2lex_files=[
            {"asset_id": str(uploaded["asset_id"]), "sha256": uploaded["sha256"]}
        ]
    )
    selection = pronunciation_selection(model, assets=store)
    reference = selection.g2lex_files[0]
    assert reference["path"] == store.get(str(uploaded["asset_id"])).path
    assert reference["sha256"] == uploaded["sha256"]

    path_model = PronunciationSelectionModel(
        g2lex_files=[{"path": "/etc/passwd", "sha256": "0" * 64}]
    )
    with pytest.raises(InputValidationError, match="managed server upload"):
        pronunciation_selection(path_model, assets=store)

    request = AudiobookRequestModel(
        source="book.epub",
        engine_options={"g2lex_files": [{"path": "/etc/passwd"}]},
    )
    with pytest.raises(InputValidationError, match="managed server upload"):
        application_request(request, assets=store)


def test_job_request_snapshot_retains_asset_pin_and_detects_changed_bytes(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path / "state")
    uploaded = _upload(client, b"word\\tW ER D\\n")
    store = client.app.state.pronunciation_assets
    request = application_request(
        AudiobookRequestModel(
            source="book.epub",
            pronunciation=PronunciationSelectionModel(
                g2lex_files=[{"asset_id": str(uploaded["asset_id"])}]
            ),
        ),
        assets=store,
    )

    view = _audiobook_request_view(request, store)
    view_reference = view["pronunciation"]["g2lex_files"][0]
    assert view_reference["asset_id"] == uploaded["asset_id"]
    assert "path" not in view_reference

    snapshot = _request_data(request)
    reference = snapshot["pronunciation"]["g2lex_files"][0]
    assert reference["asset_id"] == uploaded["asset_id"]
    assert reference["sha256"] == uploaded["sha256"]
    assert reference["path"] == store.get(str(uploaded["asset_id"])).path.as_posix()

    restored = application_request(
        AudiobookRequestModel.model_validate(snapshot), allow_managed_paths=True
    )
    restored_reference = restored.pronunciation.g2lex_files[0]
    assert restored_reference["sha256"] == uploaded["sha256"]

    store.get(str(uploaded["asset_id"])).path.write_bytes(b"changed after submission")
    with pytest.raises(InputValidationError, match="content changed"):
        store.resolve_reference(str(uploaded["asset_id"]), str(uploaded["sha256"]))


def test_document_profile_pronunciation_settings_are_role_scoped(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path / "state")
    uploaded = _upload(client, b"word\\tW ER D\\n")
    body = DocumentVoiceProfileCreateRequest(
        source="book.ssmd",
        output="profile.json",
        engine="test-engine",
        target="test-target",
        language="en",
        pronunciation={
            "narrator": PronunciationSelectionModel(lexicons=["named-en"]),
            "character": PronunciationSelectionModel(
                g2lex_files=[{"asset_id": str(uploaded["asset_id"])}]
            ),
        },
    )

    request = readio_document_profile_request(
        body, assets=client.app.state.pronunciation_assets
    )
    options = request["options"]
    assert options["narrator"] == {"lexicons": ("named-en",)}
    assert options["character"]["g2lex_files"][0]["asset_id"] == uploaded["asset_id"]
    assert "g2lex_files" not in options["narrator"]
    assert "lexicons" not in options["character"]

    unsafe = DocumentVoiceProfileCreateRequest(
        source="book.ssmd",
        output="profile.json",
        engine="test-engine",
        target="test-target",
        language="en",
        options={"character": {"g2lex_files": [{"path": "/etc/passwd"}]}},
    )
    with pytest.raises(InputValidationError, match="pronunciation object"):
        readio_document_profile_request(
            unsafe, assets=client.app.state.pronunciation_assets
        )


def test_speech_engine_options_use_managed_pronunciation_selection(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path / "state")
    uploaded = _upload(client, b"word\tW ER D\n")
    request = SpeechSynthesizeRequestModel(
        text="test",
        engine_options={"g2lex_files": [{"asset_id": str(uploaded["asset_id"])}]},
    )
    speak = readio_speak_request(request, assets=client.app.state.pronunciation_assets)
    assert speak.engine_options == {}
    assert speak.pronunciation.g2lex_files is not None
    assert speak.pronunciation.g2lex_files[0]["asset_id"] == uploaded["asset_id"]

    direct_path = SpeechSynthesizeRequestModel(
        text="test", engine_options={"g2lex_files": ["/etc/passwd"]}
    )
    with pytest.raises(InputValidationError):
        readio_speak_request(direct_path, assets=client.app.state.pronunciation_assets)


def test_catalog_inspection_omits_server_local_paths(tmp_path: Path) -> None:
    client = _client(tmp_path / "state")
    response = client.get(
        "/api/v1/catalog/lexicons/inspect?selector=default&engine=test-engine",
        headers={"Authorization": "Bearer pronunciation-token"},
    )
    assert response.status_code == 200
    assert response.json()["selector"] == "default"
    assert "path" not in response.json()
    assert "/private/server" not in response.text
    assert response.json()["diagnostics"] == ["[server path omitted]"]


def test_narration_stack_route_omits_all_server_file_paths(tmp_path: Path) -> None:
    project = tmp_path / "project.ttsforge"
    backend = _NarrationBackend(AudiobookRequest(source=tmp_path / "book.epub"))
    catalog = _Catalog()
    app = create_app(
        token="pronunciation-token",
        state_dir=tmp_path / "state",
        services=SimpleNamespace(
            audiobook=backend,
            catalog=catalog,
            conversion=None,
        ),
    )
    client = TestClient(app)
    uploaded = _upload(client, b"word\\tW ER D\\n")
    asset = app.state.pronunciation_assets.get(str(uploaded["asset_id"]))
    backend.request = AudiobookRequest(
        source=tmp_path / "book.epub",
        project=project,
        language="en",
        engine="test-engine",
        target="test-target",
        pronunciation=PronunciationSelection(
            g2lex_files=(
                {
                    "asset_id": asset.asset_id,
                    "path": asset.path,
                    "sha256": asset.sha256,
                },
            )
        ),
    )
    catalog.stack = {
        "engine": "test-engine",
        "language": "en",
        "target": "test-target",
        "sources": [
            {
                "kind": "local_g2lex",
                "status": "available",
                "path": str(asset.path),
                "sha256": asset.sha256,
                "selected": True,
                "effective": True,
                "diagnostics": [],
            },
            {
                "kind": "local_g2lex",
                "status": "available",
                "path": "/private/server/unmanaged.g2lex",
                "selected": True,
                "effective": None,
                "diagnostics": ["Could not inspect /private/server/unmanaged.g2lex"],
            },
        ],
        "precedence": ["local G2Lex"],
        "fallback": [],
        "unresolved": False,
        "diagnostics": ["Inspection detail: /private/server/state"],
    }

    response = client.get(
        "/api/v1/projects/narrations/primary/pronunciation-stack",
        params={"project": str(project)},
        headers={"Authorization": "Bearer pronunciation-token"},
    )
    assert response.status_code == 200, response.text
    sources = response.json()["sources"]
    assert sources[0]["asset_id"] == asset.asset_id
    assert sources[1]["status"] == "unavailable"
    assert "path" not in sources[0]
    assert str(asset.path) not in response.text
    assert "/private/server" not in response.text
