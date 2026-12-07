from __future__ import annotations

import wave
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import readio.api as readio_api
from fastapi.testclient import TestClient

from ttsforge.server.app import create_app


def _client(tmp_path: Path, readio: object) -> TestClient:
    services = SimpleNamespace(audiobook=None, catalog=None, conversion=None)
    app = create_app(
        token="speech-token",
        state_dir=tmp_path / "state",
        services=services,
        readio=readio,
    )
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer speech-token"}


def test_inventory_delegates_to_readio_with_bounded_context_and_no_source_mutation(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.txt"
    source.write_text("ART appears twice: ART. Also art.\n", encoding="utf-8")
    profile_path = tmp_path / "speech.toml"
    api = readio_api.Readio()
    api.save_speech_replacement_profile(
        readio_api.SpeechReplacementProfileWriteRequest(
            path=profile_path,
            replacements={"ART": "art"},
        )
    )
    original = source.read_bytes()
    client = _client(tmp_path, api)

    response = client.post(
        "/api/v1/profiles/speech/inventory",
        headers=_headers(),
        json={
            "source": str(source),
            "speech_profile": str(profile_path),
            "spacy": "off",
            "max_contexts": 1,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    candidate = next(item for item in payload["candidates"] if item["surface"] == "ART")
    assert "profile-covered" in candidate["reasons"]
    assert candidate["profile_replacement"] == "art"
    assert candidate["profile_shadowed"] is False
    assert len(candidate["occurrences"]) <= 1
    assert payload["profile"]["fingerprint"]
    assert source.read_bytes() == original


class _ShadowedInventoryReadio:
    def __init__(self) -> None:
        self.request: readio_api.SpeechInventoryRequest | None = None

    def inspect_source(self, source: Path) -> object:
        return SimpleNamespace(source=source, kind="document")

    def inventory_speech_replacements(
        self,
        request: readio_api.SpeechInventoryRequest,
    ) -> readio_api.SpeechInventoryResult:
        self.request = request
        occurrence = readio_api.SpeechInventoryOccurrenceInfo(
            section_id="document-0001",
            section_index=1,
            paragraph_index=2,
            context="Only this bounded context.",
            pos=None,
            proper_noun=None,
            lemma=None,
        )
        candidate = readio_api.SpeechInventoryCandidateInfo(
            surface="ART",
            count=3,
            reasons=("all-caps",),
            section_ids=("document-0001",),
            existing_spoken_forms=("art",),
            profile_replacement="art",
            profile_shadowed=True,
            occurrences=(occurrence,),
        )
        return readio_api.SpeechInventoryResult(
            source=request.source,
            chapters=("document-0001",),
            candidates=(candidate,),
            profile=None,
        )


def test_inventory_preserves_shadowed_profile_state_and_request_bounds(
    tmp_path: Path,
) -> None:
    source = tmp_path / "document.txt"
    source.write_text("ART.\n", encoding="utf-8")
    readio = _ShadowedInventoryReadio()
    client = _client(tmp_path, readio)

    response = client.post(
        "/api/v1/profiles/speech/inventory",
        headers=_headers(),
        json={
            "source": str(source),
            "chapters": "1-2",
            "language": "en-US",
            "spacy": "md",
            "include_existing": False,
            "max_contexts": 1,
        },
    )

    assert response.status_code == 200
    candidate = response.json()["candidates"][0]
    assert candidate["profile_shadowed"] is True
    assert candidate["existing_spoken_forms"] == ["art"]
    assert candidate["occurrences"][0]["context"] == "Only this bounded context."
    assert readio.request is not None
    assert readio.request.source == source
    assert readio.request.chapters == "1-2"
    assert readio.request.spacy == "md"
    assert readio.request.include_existing is False
    assert readio.request.max_contexts == 1


def test_inventory_rejects_context_bounds_and_requires_auth(tmp_path: Path) -> None:
    source = tmp_path / "document.txt"
    source.write_text("ART.\n", encoding="utf-8")
    client = _client(tmp_path, readio_api.Readio())

    unauthorized = client.post(
        "/api/v1/profiles/speech/inventory",
        json={"source": str(source)},
    )
    over_limit = client.post(
        "/api/v1/profiles/speech/inventory",
        headers=_headers(),
        json={"source": str(source), "max_contexts": 11},
    )
    empty_chapters = client.post(
        "/api/v1/profiles/speech/inventory",
        headers=_headers(),
        json={"source": str(source), "chapters": " "},
    )

    assert unauthorized.status_code == 401
    assert over_limit.status_code == 400
    assert empty_chapters.status_code == 400


class _SynthesisReadio:
    def __init__(self, *, failure: Exception | None = None) -> None:
        self.request: readio_api.SpeakRequest | None = None
        self.failure = failure

    def synthesize(self, request: readio_api.SpeakRequest) -> readio_api.SpeakResult:
        self.request = request
        if self.failure is not None:
            raise self.failure
        audio = readio_api.AudioBuffer(
            audio=np.array([0.0, 0.5, -0.5], dtype=np.float32),
            sample_rate=24000,
        )
        return readio_api.SpeakResult(audio=audio, profile_id="profile-1")


def test_synthesis_returns_pcm_wav_and_maps_profile_selectors(
    tmp_path: Path,
) -> None:
    readio = _SynthesisReadio()
    client = _client(tmp_path, readio)
    text = "PRIVATE_SYNTHESIS_SENTENCE"

    response = client.post(
        "/api/v1/speech/synthesize",
        headers=_headers(),
        json={
            "text": text,
            "profile": str(tmp_path / "profile.toml"),
            "role": "narrator",
            "spacy_model_size": "lg",
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["x-ttsforge-sample-rate"] == "24000"
    assert response.headers["x-ttsforge-channels"] == "1"
    assert text not in str(response.headers)
    assert text.encode() not in response.content
    with wave.open(BytesIO(response.content), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getnframes() == 3
    assert readio.request is not None
    assert readio.request.profile == tmp_path / "profile.toml"
    assert readio.request.role == "narrator"

    assert readio.request.spacy_model_size == "lg"


def test_synthesis_rejects_empty_and_mutually_exclusive_selectors(
    tmp_path: Path,
) -> None:
    readio = _SynthesisReadio()
    client = _client(tmp_path, readio)

    empty = client.post(
        "/api/v1/speech/synthesize",
        headers=_headers(),
        json={"text": "   "},
    )
    conflict = client.post(
        "/api/v1/speech/synthesize",
        headers=_headers(),
        json={"text": "Hello", "profile": "profile.toml", "voice": "voice-a"},
    )

    assert empty.status_code == 400
    assert conflict.status_code == 400
    assert readio.request is None


def test_synthesis_failures_do_not_log_or_return_input_text(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    secret = "PRIVATE_SENTENCE_3f2a"
    readio = _SynthesisReadio(
        failure=RuntimeError(f"backend failed while rendering {secret}")
    )
    client = _client(tmp_path, readio)

    response = client.post(
        "/api/v1/speech/synthesize",
        headers=_headers(),
        json={
            "text": secret,
            "engine": "kokoro",
            "target": "v1.0",
            "voice": "af_heart",
        },
    )

    assert response.status_code == 422
    assert secret not in response.text
    assert secret not in caplog.text


def test_speech_routes_have_typed_authenticated_openapi_operations(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path, readio_api.Readio())
    schema = client.get("/openapi.json").json()
    inventory = schema["paths"]["/api/v1/profiles/speech/inventory"]["post"]
    synthesize = schema["paths"]["/api/v1/speech/synthesize"]["post"]

    assert inventory["security"] == [{"HTTPBearer": []}]
    assert inventory["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/SpeechInventoryResponseModel")
    assert synthesize["security"] == [{"HTTPBearer": []}]
    assert synthesize["responses"]["200"]["content"]["audio/wav"]["schema"] == {
        "type": "string",
        "format": "binary",
    }
