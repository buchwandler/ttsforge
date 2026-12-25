"""TTSForge delegates all synthesis/backend ownership to Readio."""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = pytest.importorskip("tomli")


PROJECT = Path(__file__).parents[1]
BACKEND_DISTRIBUTIONS = (
    "pykokoro",
    "kokorog2p",
    "phrasplit",
    "ssmd",
    "epub2text",
    "ssmdconvert",
    "utterplan",
    "voicerender",
    "audiocompose",
    "audioexport",
    "piper",
    "pipersynth",
    "pocketsynth",
    "kittensynth",
    "kitten2synth",
    "supertonicsynth",
    "silenciosynth",
    "soprosynth",
    "audiosig",
    "soundfile",
)


def _metadata() -> dict[str, object]:
    return tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))


def test_readio_requirement_uses_the_released_preflight_api_floor() -> None:
    dependencies = _metadata()["project"]["dependencies"]
    readio = [
        item for item in dependencies if item.split("[", 1)[0].startswith("readio")
    ]

    assert readio == ["readio>=0.6.15,<0.7"]


def test_ttsforge_does_not_declare_backend_engines_but_pins_voicerender_api() -> None:
    metadata = _metadata()["project"]
    declared = [*metadata["dependencies"]]
    for extra in metadata.get("optional-dependencies", {}).values():
        declared.extend(extra)

    names = {
        item.split("[", 1)[0].split(">", 1)[0].split("=", 1)[0] for item in declared
    }
    assert "voicerender>=0.2.17,<0.3" in metadata["dependencies"]
    assert not names.intersection(set(BACKEND_DISTRIBUTIONS) - {"voicerender"})
    assert not {"cpu", "gpu", "openvino", "directml", "coreml"}.intersection(
        metadata.get("optional-dependencies", {})
    )


def test_server_and_studio_extras_define_the_optional_runtime() -> None:
    extras = _metadata()["project"]["optional-dependencies"]
    assert extras["server"] == [
        "fastapi>=0.115,<1",
        "pydantic>=2.9,<3",
        "uvicorn>=0.32,<1",
        "python-multipart>=0.0.20,<1",
        "opentelemetry-api<1.46",
    ]
    assert extras["studio"] == [
        "fastapi>=0.115,<1",
        "pydantic>=2.9,<3",
        "uvicorn>=0.32,<1",
        "python-multipart>=0.0.20,<1",
        "opentelemetry-api<1.46",
        "readio[spacy,documents]>=0.6.15,<0.7",
    ]
    assert "opentelemetry-api<1.46" in extras["desktop"]


def test_studio_readio_extra_does_not_force_synthesis_engines() -> None:
    studio = _metadata()["project"]["optional-dependencies"]["studio"]
    readio = [item for item in studio if item.split("[", 1)[0].startswith("readio")]

    assert len(readio) == 1
    extras = set(readio[0].split("[", 1)[1].split("]", 1)[0].split(","))
    assert extras == {"spacy", "documents"}
    assert not extras.intersection(
        {"kokoro", "piper", "pocket", "kitten", "supertonic", "inflect"}
    )
