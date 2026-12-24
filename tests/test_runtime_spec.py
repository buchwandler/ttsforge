from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from ttsforge.runtime.spec import (
    RuntimeSpecError,
    load_runtime_spec,
    parse_runtime_spec,
)

BASE_SPEC = {
    "schema": "ttsforge-runtime",
    "version": 1,
    "python": {"version": "3.13"},
    "ttsforge": {"version": "0.6.0"},
    "platform": {"os": "linux", "arch": "x86_64", "accelerator": "cpu"},
    "engines": {"enabled": ["kokoro"]},
    "models": {"spacy": {"languages": ["en"], "size": "lg"}},
}


def test_parse_runtime_spec_normalizes_defaults_and_model_identity() -> None:
    data = copy.deepcopy(BASE_SPEC)
    data["models"]["spacy"].update(
        provider="spacy",
        model_id="en_core_web_lg",
        revision="refs/heads/model-v1",
        checksum="A" * 64,
        license="MIT",
        availability="available",
    )

    spec = parse_runtime_spec(data, known_engine_ids={"kokoro"})

    assert spec.platform.runtime == "native"
    assert spec.enabled_engines == ("kokoro",)
    assert spec.models[0].model_id == "en_core_web_lg"
    assert spec.models[0].revision == "refs/heads/model-v1"
    assert spec.models[0].checksum == f"sha256:{'a' * 64}"
    assert spec.spec_hash.startswith("sha256:")
    assert json.loads(spec.canonical_json)["version"] == 1


def test_json_and_toml_load_to_the_same_canonical_spec(tmp_path: Path) -> None:
    toml_path = tmp_path / "runtime.toml"
    json_path = tmp_path / "runtime.json"
    toml_path.write_text(
        'schema = "ttsforge-runtime"\n'
        "version = 1\n"
        '[python]\nversion = "3.13"\n'
        '[ttsforge]\nversion = "0.6.0"\n'
        '[platform]\nos = "linux"\narch = "x86_64"\naccelerator = "cpu"\n'
        '[engines]\nenabled = ["kokoro"]\n'
        '[models.spacy]\nlanguages = ["en"]\nsize = "lg"\n',
        encoding="utf-8",
    )
    json_path.write_text(json.dumps(BASE_SPEC), encoding="utf-8")

    toml_spec = load_runtime_spec(toml_path, known_engine_ids={"kokoro"})
    json_spec = load_runtime_spec(json_path, known_engine_ids={"kokoro"})

    assert toml_spec.canonical_json == json_spec.canonical_json
    assert toml_spec.spec_hash == json_spec.spec_hash


def test_platform_default_does_not_change_spec_identity() -> None:
    explicit = copy.deepcopy(BASE_SPEC)
    explicit["platform"]["runtime"] = "native"

    assert (
        parse_runtime_spec(BASE_SPEC, known_engine_ids={"kokoro"}).spec_hash
        == parse_runtime_spec(explicit, known_engine_ids={"kokoro"}).spec_hash
    )


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("unexpected",), True, "document.unexpected: unknown field"),
        (
            ("platform", "index"),
            "https://example.invalid/simple",
            "platform.index: unknown field",
        ),
        (("platform", "accelerator"), "rocm", "platform.accelerator: ROCm"),
        (
            ("python", "version"),
            "3.9",
            "python.version: must be a supported Python version",
        ),
        (
            ("engines", "enabled"),
            ["missing-engine"],
            "engines.enabled: unknown Readio engine ID",
        ),
        (
            ("models", "spacy", "provider"),
            "https://models.invalid",
            "models.spacy.provider: URLs",
        ),
        (
            ("models", "spacy", "local_path"),
            "/models/spacy",
            "models.spacy.local_path: unknown field",
        ),
    ],
)
def test_runtime_spec_errors_name_the_invalid_field(
    path: tuple[str, ...], value: object, message: str
) -> None:
    data = copy.deepcopy(BASE_SPEC)
    target = data
    for part in path[:-1]:
        target = target.setdefault(part, {})
    target[path[-1]] = value

    with pytest.raises(RuntimeSpecError, match=message):
        parse_runtime_spec(data, known_engine_ids={"kokoro"})


def test_platform_accelerator_combinations_are_checked() -> None:
    data = copy.deepcopy(BASE_SPEC)
    data["platform"].update(os="linux", arch="x86_64", accelerator="metal")
    with pytest.raises(RuntimeSpecError, match="platform.accelerator: Metal"):
        parse_runtime_spec(data, known_engine_ids={"kokoro"})

    data["platform"].update(os="linux", arch="aarch64", accelerator="cuda")
    with pytest.raises(RuntimeSpecError, match="platform.accelerator: CUDA"):
        parse_runtime_spec(data, known_engine_ids={"kokoro"})

    data["platform"].update(
        os="macos", arch="aarch64", accelerator="cpu", runtime="container"
    )
    with pytest.raises(
        RuntimeSpecError, match="platform.runtime: container targets must use Linux"
    ):
        parse_runtime_spec(data, known_engine_ids={"kokoro"})


def test_provider_and_model_id_must_be_declared_together() -> None:
    data = copy.deepcopy(BASE_SPEC)
    data["models"]["spacy"]["provider"] = "spacy"

    with pytest.raises(RuntimeSpecError, match="models.spacy: provider and model_id"):
        parse_runtime_spec(data, known_engine_ids={"kokoro"})


def test_engine_ids_are_checked_against_readio_public_metadata() -> None:
    from readio.api import Readio

    engine_id = Readio().list_engines()[0].id
    data = copy.deepcopy(BASE_SPEC)
    data["engines"]["enabled"] = [engine_id]

    assert parse_runtime_spec(data).enabled_engines == (engine_id,)


def test_duplicate_json_fields_are_rejected(tmp_path: Path) -> None:
    source = tmp_path / "runtime.json"
    source.write_text(
        '{"schema":"ttsforge-runtime","schema":"other"}', encoding="utf-8"
    )

    with pytest.raises(RuntimeSpecError, match="duplicate JSON field 'schema'"):
        load_runtime_spec(source, known_engine_ids={"kokoro"})


def test_runtime_spec_schema_is_versioned_and_strict() -> None:
    schema_path = Path(__file__).parents[1] / "schemas/ttsforge-runtime-v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    assert schema["$id"] == "urn:ttsforge:runtime:v1"
    assert schema["additionalProperties"] is False
    assert schema["properties"]["schema"]["const"] == "ttsforge-runtime"
    assert schema["properties"]["version"]["const"] == 1
