from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import readio.api as readio_api
from fastapi.testclient import TestClient

from ttsforge.server.app import create_app


def _client(tmp_path: Path, readio: object) -> TestClient:
    services = SimpleNamespace(audiobook=None, catalog=None, conversion=None)
    app = create_app(
        token="profile-token",
        state_dir=tmp_path / "state",
        services=services,
        readio=readio,
    )
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer profile-token"}


def _voice_profile(path: Path) -> readio_api.VoiceProfileInspection:
    role = readio_api.VoiceProfileRoleInfo(
        role="narrator",
        engine="kokoro",
        target="v1.0",
        language="en-US",
        voice="af_heart",
        speaker=None,
        options={"speed": 0.9},
        binding_details={"engine": "kokoro", "voice": "af_heart"},
    )
    return readio_api.VoiceProfileInspection(
        path=path.resolve(),
        profile_id="profile-1",
        default_role="narrator",
        roles=(role,),
    )


class _ProfileReadio:
    def __init__(self) -> None:
        self.created_document_profile: dict[str, object] | None = None
        self.inspected: list[Path] = []

    def inspect_voice_profile(
        self, path: str | Path
    ) -> readio_api.VoiceProfileInspection:
        profile_path = Path(path)
        self.inspected.append(profile_path)
        return _voice_profile(profile_path)

    def create_document_profile(self, **kwargs: object) -> object:
        self.created_document_profile = kwargs
        output = Path(kwargs["output"])
        output.write_text("created profile", encoding="utf-8")
        return object()


def test_voice_profile_inspection_normalizes_public_readio_result(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "renderprofile.toml"
    readio = _ProfileReadio()
    client = _client(tmp_path, readio)

    response = client.post(
        "/api/v1/profiles/voice/inspect",
        headers=_headers(),
        json={"path": str(profile_path)},
    )

    assert response.status_code == 200
    assert response.json() == {
        "path": str(profile_path.resolve()),
        "profile_id": "profile-1",
        "default_role": "narrator",
        "roles": [
            {
                "role": "narrator",
                "engine": "kokoro",
                "target": "v1.0",
                "language": "en-US",
                "voice": "af_heart",
                "speaker": None,
                "options": {"speed": 0.9},
                "binding_details": {"engine": "kokoro", "voice": "af_heart"},
            }
        ],
    }
    assert readio.inspected == [profile_path]


def test_simple_voice_profile_creation_delegates_to_public_readio(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    readio = _ProfileReadio()
    captured: dict[str, object] = {}

    def create_profile(**kwargs: object) -> object:
        captured.update(kwargs)
        Path(kwargs["output"]).write_text("created profile", encoding="utf-8")
        return object()

    monkeypatch.setattr(readio_api, "create_profile", create_profile)
    output = tmp_path / "simple.renderprofile.toml"
    reference = tmp_path / "reference.wav"
    client = _client(tmp_path, readio)

    response = client.post(
        "/api/v1/profiles/voice",
        headers=_headers(),
        json={
            "engine": "kokoro",
            "target": "v1.0",
            "language": "en-US",
            "output": str(output),
            "voice": "af_heart",
            "reference_wav": str(reference),
            "options": {"speed": 0.9},
        },
    )

    assert response.status_code == 201
    assert captured["output"] == output
    assert captured["reference_wav"] == reference
    assert captured["force"] is False
    assert response.json()["roles"][0]["voice"] == "af_heart"


def test_document_cast_creation_delegates_mappings_and_replace_to_readio(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cast.ssmd.md"
    source.write_text("voice text\n", encoding="utf-8")
    output = tmp_path / "cast.renderprofile.toml"
    readio = _ProfileReadio()
    client = _client(tmp_path, readio)

    response = client.post(
        "/api/v1/profiles/voice/document",
        headers=_headers(),
        json={
            "source": str(source),
            "output": str(output),
            "engine": "kokoro",
            "target": "v1.0",
            "language": "en-US",
            "voices": {"narrator": "af_heart", "host": "af_sarah"},
            "aliases": {"guest": "host"},
            "options": {"host": {"speed": 0.95}},
            "default_role": "narrator",
            "replace": True,
        },
    )

    assert response.status_code == 201
    assert readio.created_document_profile == {
        "source": source,
        "output": output,
        "engine": "kokoro",
        "target": "v1.0",
        "language": "en-US",
        "voices": {"narrator": "af_heart", "host": "af_sarah"},
        "speakers": {},
        "aliases": {"guest": "host"},
        "options": {"host": {"speed": 0.95}},
        "default_role": "narrator",
        "offline": False,
        "refresh": False,
        "force": True,
    }
    assert response.json()["path"] == str(output.resolve())


def test_document_cast_role_and_alias_errors_are_normal_api_errors(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cast.ssmd.md"
    source.write_text(
        """:::{voice="narrator"}
Narration.
:::
:::{voice="host"}
Hello.
:::
:::{voice="guest"}
Welcome.
:::
:::{voice="analyst"}
Analysis.
:::
""",
        encoding="utf-8",
    )
    client = _client(tmp_path, readio_api.Readio())
    base = {
        "source": str(source),
        "output": str(tmp_path / "cast.renderprofile.toml"),
        "engine": "kokoro",
        "target": "v1.0",
        "language": "en-US",
    }

    missing_role = client.post(
        "/api/v1/profiles/voice/document",
        headers=_headers(),
        json={**base, "voices": {"narrator": "af_heart", "guest": "am_michael"}},
    )
    alias_cycle = client.post(
        "/api/v1/profiles/voice/document",
        headers=_headers(),
        json={
            **base,
            "voices": {
                "narrator": "af_heart",
                "host": "af_sarah",
            },
            "aliases": {"analyst": "guest", "guest": "analyst"},
        },
    )

    assert missing_role.status_code == 400
    assert "missing role bindings" in missing_role.json()["error"]["message"]
    assert alias_cycle.status_code == 400
    assert "cyclic role alias" in alias_cycle.json()["error"]["message"]
    assert not Path(base["output"]).exists()


def test_profile_creation_refuses_existing_outputs_without_replace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output = tmp_path / "existing.renderprofile.toml"
    output.write_text("keep", encoding="utf-8")

    def unexpected_create(**_kwargs: object) -> object:
        pytest.fail("existing profile must not be overwritten")

    monkeypatch.setattr(readio_api, "create_profile", unexpected_create)
    client = _client(tmp_path, _ProfileReadio())
    response = client.post(
        "/api/v1/profiles/voice",
        headers=_headers(),
        json={
            "engine": "kokoro",
            "target": "v1.0",
            "language": "en-US",
            "output": str(output),
        },
    )

    assert response.status_code == 409
    assert output.read_text(encoding="utf-8") == "keep"


def test_speech_profile_save_inspect_collision_and_replace(tmp_path: Path) -> None:
    profile_path = tmp_path / "speech-replacements.toml"
    client = _client(tmp_path, readio_api.Readio())
    initial = {
        "path": str(profile_path),
        "derive_possessives": True,
        "replacements": {"ART": "art", "B-E": "B E"},
    }

    saved = client.put(
        "/api/v1/profiles/speech",
        headers=_headers(),
        json=initial,
    )

    assert saved.status_code == 200
    payload = saved.json()
    assert payload["schema"] == "ssmdconvert-speech-profile"
    assert payload["valid"] is True
    assert payload["effective_replacements"]["ART's"] == "art's"
    assert payload["effective_replacements"]["B-E’s"] == "B E’s"
    assert payload["fingerprint"]

    inspected = client.post(
        "/api/v1/profiles/speech/inspect",
        headers=_headers(),
        json={"path": str(profile_path)},
    )
    collision = client.put(
        "/api/v1/profiles/speech",
        headers=_headers(),
        json={**initial, "replacements": {"ART": "artist"}},
    )
    replaced = client.put(
        "/api/v1/profiles/speech",
        headers=_headers(),
        json={**initial, "replacements": {"ART": "artist"}, "replace": True},
    )

    assert inspected.status_code == 200
    assert inspected.json() == payload
    assert collision.status_code == 409
    assert replaced.status_code == 200
    assert replaced.json()["replacements"] == {"ART": "artist"}
    assert replaced.json()["fingerprint"] != payload["fingerprint"]


def test_invalid_profiles_return_normal_api_error_envelopes(tmp_path: Path) -> None:
    voice_profile = tmp_path / "invalid.renderprofile.toml"
    speech_profile = tmp_path / "invalid-speech.toml"
    voice_profile.write_text("not a render profile\n", encoding="utf-8")
    speech_profile.write_text("not = a = profile\n", encoding="utf-8")
    client = _client(tmp_path, readio_api.Readio())

    voice = client.post(
        "/api/v1/profiles/voice/inspect",
        headers=_headers(),
        json={"path": str(voice_profile)},
    )
    speech = client.post(
        "/api/v1/profiles/speech/inspect",
        headers=_headers(),
        json={"path": str(speech_profile)},
    )

    assert voice.status_code == 422
    assert voice.json()["error"]["message"]
    assert speech.status_code == 422
    assert speech.json()["error"]["message"]


def test_profile_routes_are_authenticated_and_typed_in_openapi(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path, _ProfileReadio())
    schema = client.get("/openapi.json").json()
    operations = {
        ("post", "/api/v1/profiles/voice/inspect"): "VoiceProfileResponseModel",
        ("post", "/api/v1/profiles/voice"): "VoiceProfileResponseModel",
        ("post", "/api/v1/profiles/voice/document"): "VoiceProfileResponseModel",
        (
            "post",
            "/api/v1/profiles/speech/inspect",
        ): "SpeechReplacementProfileResponseModel",
        ("put", "/api/v1/profiles/speech"): "SpeechReplacementProfileResponseModel",
    }

    for (method, path), response_model in operations.items():
        operation = schema["paths"][path][method]
        assert operation["security"] == [{"HTTPBearer": []}]
        success_code = (
            "201"
            if method == "post"
            and path
            in {
                "/api/v1/profiles/voice",
                "/api/v1/profiles/voice/document",
            }
            else "200"
        )
        response_schema = operation["responses"][success_code]["content"][
            "application/json"
        ]["schema"]["$ref"]
        assert response_schema.endswith(f"/{response_model}")

    unauthorized = client.post(
        "/api/v1/profiles/voice/inspect",
        json={"path": str(tmp_path / "profile.toml")},
    )
    assert unauthorized.status_code == 401
