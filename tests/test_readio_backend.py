"""Delegation tests for TTSForge's narrow Readio API adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from readio.api import (
    CompositionOptions,
    ExportOptions,
    Readio,
    RenderIntent,
    RenderRequest,
    VoiceRenderOptions,
    WorkflowEvent,
    WorkflowStageError,
)

import ttsforge.readio_backend as backend_module
from ttsforge.application.errors import InputValidationError, WorkflowFailureError
from ttsforge.application.events import ApplicationEvent
from ttsforge.application.models import (
    AudiobookMetadata,
    AudiobookRequest,
    ProjectPaths,
    PronunciationSelection,
    WorkflowArtifactView,
)
from ttsforge.application.serialization import json_value
from ttsforge.readio_backend import ReadioBackend, create_readio


def test_create_readio_constructs_the_public_gateway() -> None:
    assert isinstance(create_readio(), Readio)


def test_source_and_catalog_calls_use_the_readio_instance_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path("book.epub")
    inspection = SimpleNamespace(
        source=source,
        kind="book",
        metadata={
            "title": "Book",
            "subtitle": "Sub title",
            "narrator": "Human narrator",
            "series": "Series",
            "series_index": "3",
            "publisher": "Publisher",
            "year": "2024",
            "authors": ["Writer One", "Writer Two"],
            "language": "en",
        },
        chapters=(
            SimpleNamespace(number=1, title="Opening", source_id="c1", char_count=120),
        ),
    )
    api = backend_module.readio_api
    engine = api.EngineInfo("piper", "1.0", True, True, ("voices",))
    target = api.TargetInfo(
        id="en-us-medium",
        languages=("en-us",),
        status="ready",
        runtime_available=True,
        default_voice="lessac",
        voice_count=1,
        qualities=(),
        voice_mode="named",
        sample_rate=22050,
        features=("voices",),
        reference_only=False,
    )
    option = api.EngineOptionInfo(
        name="device",
        value_type="string",
        required=False,
        default="cpu",
        choices=("cpu",),
        minimum=None,
        maximum=None,
        description="Runtime device",
        identity_affecting=False,
        runtime_only=True,
    )
    voice = api.VoiceInfo(
        "lessac", "en-us", "en-US", "English", "female", "builtin", True, True
    )
    calls: list[tuple[str, object]] = []

    def inspect_source(path: Path) -> object:
        calls.append(("source", path))
        return inspection

    def list_engines() -> tuple[object, ...]:
        calls.append(("engines", None))
        return (engine,)

    def list_targets(selected_engine: str, **kwargs: object) -> tuple[object, ...]:
        calls.append(("targets", (selected_engine, kwargs)))
        return (target,)

    def list_engine_options(
        selected_engine: str, **kwargs: object
    ) -> tuple[object, ...]:
        calls.append(("options", (selected_engine, kwargs)))
        return (option,)

    def list_voices(**kwargs: object) -> tuple[object, ...]:
        calls.append(("voices", kwargs))
        return (voice,)

    def inspect_voice(selector: str, **kwargs: object) -> str:
        calls.append(("voice", (selector, kwargs)))
        return "detail"

    monkeypatch.setattr(api, "inspect_voice", inspect_voice)
    backend = ReadioBackend(
        app=cast(
            Readio,
            SimpleNamespace(
                inspect_source=inspect_source,
                list_engines=list_engines,
                list_targets=list_targets,
                list_engine_options=list_engine_options,
                list_voices=list_voices,
            ),
        )
    )

    view = backend.inspect_source(source)
    assert view.title == "Book"
    assert view.author == "Writer One, Writer Two"
    assert view.language == "en"
    assert view.metadata.subtitle == "Sub title"
    assert view.metadata.narrator == "Human narrator"
    assert view.metadata.series == "Series"
    assert view.metadata.series_number == "3"
    assert view.metadata.publisher == "Publisher"
    assert view.metadata.year == "2024"
    assert view.chapters[0].source_id == "c1"
    assert backend.list_engines() == (engine,)
    assert backend.list_targets(
        engine="piper", language="en-us", offline=True, refresh=True
    ) == (target,)
    assert backend.list_engine_options("piper", target="en-us-medium") == (option,)
    assert backend.list_voices(
        engine="piper", target="en-us-medium", language="en-us", offline=True
    ) == (voice,)
    assert backend.inspect_voice("piper:en-us-medium", language="en-us") == "detail"
    assert calls == [
        ("source", source),
        ("engines", None),
        ("targets", ("piper", {"language": "en-us", "offline": True, "refresh": True})),
        ("options", ("piper", {"target": "en-us-medium"})),
        (
            "targets",
            ("piper", {"language": "en-us", "offline": True, "refresh": False}),
        ),
        (
            "voices",
            {
                "engine": "piper",
                "target": "en-us-medium",
                "language": "en-us",
                "offline": True,
                "refresh": False,
            },
        ),
        ("voice", ("piper:en-us-medium", {"language": "en-us"})),
    ]


def test_capabilities_project_normalized_readio_capability_apis() -> None:
    api = backend_module.readio_api
    engine = api.EngineInfo("piper", "1.0", True, True, ("voices",))
    readio_caps = api.ReadioCapabilities(
        readio_version="0.6.8",
        specialists=(),
        workflow=api.WorkflowCapabilities("ready", "ready", "ready", "ready", "ready"),
        engines=(engine,),
        export_formats=(api.ExportFormatCapability("m4b", ".m4b", True),),
        warnings=("Readio warning",),
    )
    synthesis_caps = api.SynthesisCapabilities("ready", (engine,))
    app = SimpleNamespace(
        capabilities=lambda: readio_caps,
        synthesis_capabilities=lambda: synthesis_caps,
        export_capabilities=lambda: readio_caps.export_formats,
    )
    backend = ReadioBackend(app=cast(Readio, app))

    capabilities = backend.capabilities()

    assert capabilities.source_inspection is True
    assert capabilities.synthesis_preview is True
    assert capabilities.m4b_export is True
    assert capabilities.persistent_workspace is True
    assert capabilities.available_engines == ("piper",)
    assert capabilities.warnings == ("Readio warning",)


def test_engine_model_methods_map_public_api_records_and_delegate() -> None:
    api = backend_module.readio_api
    info = api.EngineModelInfo(
        engine="kitten",
        target="kitten-v1",
        quality="high",
        language="en-US",
        label="Kitten v1",
        installed=True,
        available=True,
        state="outdated",
        local_version="local-revision",
        available_version="remote-revision",
        update_state="update_available",
        bytes_installed=None,
        bytes_download=4096,
        storage_id="provider-storage-id",
        installable=True,
        updatable=True,
        removable=True,
        verifiable=True,
        reason=None,
    )
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def invoke(name: str, result: object):
        def call(*args: object, **kwargs: object) -> object:
            calls.append((name, args, kwargs))
            return result

        return call

    app = SimpleNamespace(
        list_models=invoke("list", (info,)),
        model_status=invoke("status", info),
        install_model=invoke("install", info),
        update_model=invoke("update", info),
        verify_model=invoke("verify", info),
        remove_model=invoke("remove", info),
    )
    backend = ReadioBackend(app=cast(Readio, app))

    models = backend.list_models(
        "kitten",
        language="en-US",
        installed=None,
        available=True,
        offline=True,
        refresh=True,
    )
    status = backend.model_status("kitten", "kitten-v1", quality="high")
    installed = backend.install_model(
        "kitten", "kitten-v1", quality="high", source="mirror", force=True
    )
    updated = backend.update_model("kitten", "kitten-v1", quality="high")
    verified = backend.verify_model("kitten", "kitten-v1", quality="high")
    removed = backend.remove_model("kitten", "kitten-v1", quality="high")

    expected = backend_module.EngineModelView(
        engine="kitten",
        target="kitten-v1",
        quality="high",
        language="en-US",
        label="Kitten v1",
        installed=True,
        available=True,
        state="outdated",
        local_version="local-revision",
        available_version="remote-revision",
        update_state="update_available",
        bytes_installed=None,
        bytes_download=4096,
        storage_id="provider-storage-id",
        installable=True,
        updatable=True,
        removable=True,
        verifiable=True,
        reason=None,
    )
    assert models == (expected,)
    assert (status, installed, updated, verified, removed) == (expected,) * 5
    assert calls == [
        (
            "list",
            ("kitten",),
            {
                "language": "en-US",
                "installed": None,
                "available": True,
                "offline": True,
                "refresh": True,
            },
        ),
        ("status", ("kitten", "kitten-v1"), {"quality": "high"}),
        (
            "install",
            ("kitten", "kitten-v1"),
            {"quality": "high", "source": "mirror", "force": True},
        ),
        ("update", ("kitten", "kitten-v1"), {"quality": "high"}),
        ("verify", ("kitten", "kitten-v1"), {"quality": "high"}),
        ("remove", ("kitten", "kitten-v1"), {"quality": "high"}),
    ]


def test_engine_model_readio_errors_are_normalized_by_operation_category() -> None:
    api = backend_module.readio_api
    failure = api.ReadioError("provider failure")

    def fail(*args: object, **kwargs: object) -> object:
        raise failure

    backend = ReadioBackend(
        app=cast(
            Readio,
            SimpleNamespace(list_models=fail, install_model=fail),
        )
    )

    with pytest.raises(WorkflowFailureError) as inventory_error:
        backend.list_models("kitten")
    with pytest.raises(WorkflowFailureError) as operation_error:
        backend.install_model("kitten", "kitten-v1")

    assert inventory_error.value.category == "resource inventory failure"
    assert inventory_error.value.code == "readio_error"
    assert operation_error.value.category == "resource operation failure"
    assert operation_error.value.code == "readio_error"
    assert "traceback" not in str(operation_error.value).casefold()


def test_spacy_model_inventory_maps_public_readio_api_and_normalizes_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = (
        SimpleNamespace(
            language="en-US",
            tier="sm",
            model="en_core_web_sm",
            installed=True,
            spacy_version="3.8.16",
            model_version="3.8.0",
        ),
        SimpleNamespace(
            language="en-US",
            tier="lg",
            model="en_core_web_lg",
            installed=False,
            spacy_version="3.8.16",
            model_version=None,
        ),
    )
    calls: list[str] = []
    api = backend_module.readio_api

    def list_models(language: str) -> tuple[object, ...]:
        calls.append(language)
        return models

    monkeypatch.setattr(api, "list_spacy_models", list_models)
    backend = ReadioBackend(app=cast(Readio, object()))

    assert backend.list_spacy_models("en-US") == (
        backend_module.SpacyModelView(
            language="en-US",
            tier="sm",
            model="en_core_web_sm",
            installed=True,
            spacy_version="3.8.16",
            model_version="3.8.0",
        ),
        backend_module.SpacyModelView(
            language="en-US",
            tier="lg",
            model="en_core_web_lg",
            installed=False,
            spacy_version="3.8.16",
            model_version=None,
        ),
    )
    assert calls == ["en-US"]

    def fail_inventory(language: str) -> tuple[object, ...]:
        raise api.ReadioError(f"inventory unavailable for {language}")

    monkeypatch.setattr(api, "list_spacy_models", fail_inventory)
    with pytest.raises(WorkflowFailureError) as error:
        backend.list_spacy_models("en-US")
    assert error.value.category == "spaCy model inventory failure"
    assert str(error.value) == "inventory unavailable for en-US"


def test_spacy_model_inspection_and_provisioning_use_readio_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = SimpleNamespace(
        language="en",
        tier="trf",
        model="en_core_web_trf",
        installed=False,
        spacy_version="3.8.16",
        model_version=None,
    )
    provisioned = SimpleNamespace(
        language="en",
        tier="trf",
        model="en_core_web_trf",
        installed=True,
        spacy_version="3.8.16",
        model_version="3.8.0",
    )
    calls: list[tuple[str, object]] = []
    api = backend_module.readio_api

    def inspect_model(language: str, tier: str) -> object:
        calls.append(("inspect", (language, tier)))
        return missing

    def ensure_model(language: str, tier: str, *, offline: bool) -> object:
        calls.append(("ensure", (language, tier, offline)))
        return provisioned

    monkeypatch.setattr(api, "inspect_spacy_model", inspect_model)
    monkeypatch.setattr(api, "ensure_spacy_model", ensure_model)
    backend = ReadioBackend(app=cast(Readio, object()))

    inspected = backend.inspect_spacy_model("en", "trf")
    ensured = backend.ensure_spacy_model("en", "trf")

    assert inspected.model == "en_core_web_trf"
    assert not inspected.installed
    assert ensured.installed
    assert ensured.model_version == "3.8.0"
    assert calls == [
        ("inspect", ("en", "trf")),
        ("inspect", ("en", "trf")),
        ("ensure", ("en", "trf", False)),
    ]


def test_offline_spacy_model_failure_never_calls_provisioning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    info = SimpleNamespace(
        language="en",
        tier="trf",
        model="en_core_web_trf",
        installed=False,
        spacy_version="3.8.16",
        model_version=None,
    )
    api = backend_module.readio_api
    monkeypatch.setattr(api, "inspect_spacy_model", lambda language, tier: info)
    monkeypatch.setattr(
        api,
        "ensure_spacy_model",
        lambda *args, **kwargs: pytest.fail("offline mode must not provision"),
    )
    backend = ReadioBackend(app=cast(Readio, object()))

    with pytest.raises(WorkflowFailureError) as error:
        backend.ensure_spacy_model("en", "trf", offline=True)

    assert error.value.code == "spacy_model_missing_offline"
    assert error.value.selector == "en_core_web_trf"
    with pytest.raises(ValueError, match="Only concrete spaCy model tiers"):
        backend.ensure_spacy_model("en", "auto")


def test_profile_operations_use_public_profile_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "narrator.renderprofile.toml"
    profile = object()
    calls: list[tuple[str, object]] = []

    def create_profile(**kwargs: object) -> object:
        calls.append(("create", kwargs))
        return profile

    def load_profile(path: Path) -> object:
        calls.append(("load", path))
        return profile

    def validate_profile(path: Path) -> tuple[str, ...]:
        calls.append(("validate", path))
        return ("valid",)

    api = backend_module.readio_api
    monkeypatch.setattr(api, "create_profile", create_profile)
    monkeypatch.setattr(api, "load_profile", load_profile)
    monkeypatch.setattr(api, "validate_profile", validate_profile)

    backend = ReadioBackend(app=cast(Readio, object()))
    assert (
        backend.create_profile(
            output=output,
            engine="piper",
            target="en-us-medium",
            language="en-us",
            voice="lessac",
            options={"device": "cpu"},
            offline=True,
            refresh=True,
            force=True,
        )
        is profile
    )
    assert backend.load_profile(output) is profile
    assert backend.validate_profile(output) == ("valid",)
    assert calls == [
        (
            "create",
            {
                "output": output,
                "engine": "piper",
                "target": "en-us-medium",
                "language": "en-us",
                "voice": "lessac",
                "options": {"device": "cpu"},
                "offline": True,
                "refresh": True,
                "force": True,
            },
        ),
        ("load", output),
        ("validate", output),
    ]


def test_create_profile_forwards_explicit_pronunciation_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    result = object()
    monkeypatch.setattr(
        backend_module.readio_api,
        "create_profile",
        lambda **kwargs: captured.update(kwargs) or result,
    )
    backend = ReadioBackend(app=cast(Readio, object()))
    selection = PronunciationSelection(
        lexicons=(),
        g2lex_files=(
            {
                "path": tmp_path / "dictionary.g2lex",
                "sha256": "sha256:0123456789abcdef",
                "language": "en-US",
                "phoneme_encoding": "ipa",
            },
        ),
        lexicon_data_policy="installed-only",
    )

    actual = backend.create_profile(
        output=tmp_path / "profile.renderprofile.toml",
        engine="kokoro",
        target="v1.0",
        language="en-US",
        voice="af_heart",
        options={"quality": "standard"},
        pronunciation=selection,
    )

    assert actual is result
    assert captured["lexicons"] == ()
    assert captured["g2lex_files"] == selection.g2lex_files
    assert captured["lexicon_data_policy"] == "installed-only"


def test_pronunciation_stack_uses_the_public_readio_instance_api() -> None:
    binding = {"renderer": "engine-a", "target_id": "target-a"}
    calls: list[tuple[object, str]] = []
    app = SimpleNamespace(
        inspect_pronunciation_stack=lambda value, *, language: (
            calls.append((value, language))
            or {"precedence": ["user source", "engine defaults"]}
        )
    )
    backend = ReadioBackend(app=cast(Readio, app))

    result = backend.inspect_pronunciation_stack(binding, language="en-US")

    assert result == {"precedence": ["user source", "engine defaults"]}
    assert calls == [(binding, "en-US")]


def test_save_setup_rejects_canonical_pronunciation_in_engine_options(
    tmp_path: Path,
) -> None:
    backend = ReadioBackend(app=cast(Readio, object()))
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    request = AudiobookRequest(
        source=tmp_path / "book.epub",
        output=tmp_path / "book.m4b",
        language="en-US",
        engine="engine-a",
        target="target-a",
        engine_options={"lexicons": ["stale"]},
    )

    with pytest.raises(
        backend_module.InputValidationError, match="dedicated selection"
    ):
        backend.save_setup(paths, request)


@pytest.mark.parametrize(
    ("tier", "planning_spacy"),
    [("sm", "on"), ("auto", "auto"), ("off", "off"), (None, "auto")],
)
def test_create_book_intent_maps_setup_settings_to_readio(
    tmp_path: Path, tier: str | None, planning_spacy: str
) -> None:
    backend = ReadioBackend(app=cast(Readio, object()))
    speech_profile = tmp_path / "speech.toml"

    intent = backend.create_book_intent(
        source=tmp_path / "book.epub",
        profile=tmp_path / "voice.toml",
        bundle=tmp_path / "book.ssmd-bundle",
        chapters="all",
        language="en",
        output=tmp_path / "book.m4b",
        bitrate="96k",
        cover=None,
        metadata={},
        spacy=tier,
        speech_profile=speech_profile,
        pause_timing="engaging",
    )

    assert intent.planning.spacy == planning_spacy
    assert intent.preparation.spacy == tier
    assert intent.preparation.speech_profile == speech_profile
    assert intent.projection.pause_timing == "engaging"


@pytest.mark.parametrize("chapters", ["2-4", "all"])
def test_save_setup_persists_profile_and_render_intent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, chapters: str
) -> None:
    paths = ProjectPaths.for_variant(tmp_path / "book.ttsforge", "piper-key")
    assert paths.root == tmp_path / "book.ttsforge"
    assert paths.bundle == paths.root / "book.ssmd-bundle"
    request = AudiobookRequest(
        source=tmp_path / "book.epub",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        engine_options={"quality": "high"},
        speed=1.1,
        pronunciation=PronunciationSelection(
            lexicons=("lexhint", "local-example"),
            g2lex_files=(tmp_path / "dictionary.g2lex",),
            lexicon_data_policy="installed-only",
        ),
        chapters=chapters,
        output=tmp_path / "book.m4b",
        bitrate="128k",
        target_lufs=-19.0,
        title="Book title",
        author="Writer",
        metadata=AudiobookMetadata(
            subtitle="Subtitle",
            narrator="Narrator",
            series="Series",
            series_number="2",
            language="en-US",
            publisher="Publisher",
            year="2024",
            cover=tmp_path / "cover.jpg",
        ),
        spacy="sm",
        speech_profile=tmp_path / "speech.toml",
        pause_timing="engaging",
        new_variant=True,
    )
    calls: list[tuple[str, object]] = []

    def create_profile(**kwargs: object) -> object:
        calls.append(("profile", kwargs))
        return object()

    def create_book_intent(source: Path, **kwargs: object) -> object:
        intent = object()
        calls.append(("intent", (source, kwargs, intent)))
        return intent

    def save_render_intent(intent: object, path: Path, **kwargs: object) -> Path:
        calls.append(("save", (intent, path, kwargs)))
        return path

    api = backend_module.readio_api
    monkeypatch.setattr(api, "create_profile", create_profile)
    monkeypatch.setattr(api, "create_book_intent", create_book_intent)
    monkeypatch.setattr(api, "save_render_intent", save_render_intent)
    backend = ReadioBackend(app=cast(Readio, object()))

    backend.save_setup(paths, request)

    assert calls[1] == (
        "profile",
        {
            "output": paths.profile,
            "engine": "engine-a",
            "target": "target-a",
            "language": "en-US",
            "voice": "voice-a",
            "options": {"quality": "high", "speed": 1.1},
            "offline": False,
            "lexicons": ("lexhint", "local-example"),
            "g2lex_files": (tmp_path / "dictionary.g2lex",),
            "lexicon_data_policy": "installed-only",
            "refresh": False,
            "force": False,
        },
    )
    intent_call = calls[0]
    assert intent_call[0] == "intent"
    source_arg, intent_kwargs, intent = intent_call[1]
    assert source_arg == request.source
    assert intent_kwargs == {
        "profile": paths.profile,
        "bundle": paths.bundle,
        "chapters": chapters,
        "language": "en-US",
        "output_format": "m4b",
        "output": request.output,
        "bitrate": "128k",
        "cover": tmp_path / "cover.jpg",
        "metadata": {
            "title": "Book title",
            "subtitle": "Subtitle",
            "author": "Writer",
            "narrator": "Narrator",
            "series": "Series",
            "series_index": "2",
            "language": "en-US",
            "publisher": "Publisher",
            "year": "2024",
        },
        "spacy": "on",
        "preparation": backend_module.readio_api.PreparationIntent(
            spacy="sm", speech_profile=request.speech_profile
        ),
        "projection": backend_module.readio_api.ProjectionIntent(
            pause_timing="engaging"
        ),
        "target_lufs": -19.0,
    }
    assert calls[2] == ("save", (intent, paths.intent, {"force": True}))


def test_load_setup_recovers_intent_and_default_profile_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    intent = SimpleNamespace(
        input=SimpleNamespace(source=tmp_path / "book.epub", chapters="1-3"),
        output=SimpleNamespace(
            path=tmp_path / "saved.m4b",
            bitrate="96k",
            cover=tmp_path / "cover.jpg",
            metadata={"title": "Saved", "author": "Writer"},
        ),
        compose=SimpleNamespace(target_lufs=-20.0),
    )
    role = SimpleNamespace(
        language="en-US",
        binding={
            "renderer": "engine-a",
            "target_id": "target-a",
            "voice": "voice-a",
            "options": {
                "speed": 1.2,
                "quality": "high",
                "lexicons": ["lexhint"],
                "g2lex_files": [
                    {
                        "path": tmp_path / "dictionary.g2lex",
                        "sha256": "sha256:0123456789abcdef",
                        "language": "en-US",
                        "phoneme_encoding": "ipa",
                    }
                ],
                "lexicon_data_policy": "installed-only",
            },
        },
    )
    guide_role = SimpleNamespace(
        language="de-DE",
        binding={
            "renderer": "engine-b",
            "target_id": "target-b",
            "voice": "voice-b",
            "options": {"lexicons": ["guide-only"]},
        },
    )
    profile = SimpleNamespace(
        default_role="narrator",
        roles={"narrator": role, "guide": guide_role},
    )
    calls: list[tuple[str, object]] = []
    api = backend_module.readio_api
    monkeypatch.setattr(
        api, "load_render_intent", lambda path: calls.append(("intent", path)) or intent
    )
    monkeypatch.setattr(api, "load_profile", lambda path: profile)
    monkeypatch.setattr(
        api, "validate_profile", lambda path: calls.append(("validate", path))
    )
    backend = ReadioBackend(app=cast(Readio, object()))

    request = backend.load_setup(paths)

    assert request.source == tmp_path / "book.epub"
    assert request.chapters == "1-3"
    assert request.output == tmp_path / "saved.m4b"
    assert request.engine == "engine-a"
    assert request.target == "target-a"
    assert request.voice == "voice-a"
    assert request.speed == 1.2
    assert request.engine_options == {"quality": "high"}
    assert request.pronunciation.lexicons == ("lexhint",)
    assert request.pronunciation.g2lex_files == (
        {
            "path": tmp_path / "dictionary.g2lex",
            "sha256": "sha256:0123456789abcdef",
            "language": "en-US",
            "phoneme_encoding": "ipa",
        },
    )
    assert request.pronunciation.lexicon_data_policy == "installed-only"
    assert request.title == "Saved"
    assert request.author == "Writer"
    assert calls == [("intent", paths.intent)]


def test_load_setup_recovers_spacy_profile_and_pause_timing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    speech_profile = tmp_path / "speech.toml"
    intent = SimpleNamespace(
        input=SimpleNamespace(source=tmp_path / "book.epub", chapters="all"),
        output=SimpleNamespace(
            path=tmp_path / "saved.m4b",
            bitrate="96k",
            cover=None,
            metadata={},
        ),
        compose=SimpleNamespace(target_lufs=-18.0),
        preparation=SimpleNamespace(spacy="md", speech_profile=speech_profile),
        projection=SimpleNamespace(pause_timing="natural"),
    )
    role = SimpleNamespace(
        language="en",
        binding={
            "renderer": "engine-a",
            "target_id": "target-a",
            "voice": None,
            "options": {},
        },
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})
    api = backend_module.readio_api
    monkeypatch.setattr(api, "load_render_intent", lambda path: intent)
    monkeypatch.setattr(api, "load_profile", lambda path: profile)
    monkeypatch.setattr(api, "validate_profile", lambda path: ())
    backend = ReadioBackend(app=cast(Readio, object()))

    request = backend.load_setup(paths)

    assert request.spacy == "md"
    assert request.speech_profile == speech_profile
    assert request.pause_timing == "natural"
    assert request.chapters == "all"

    assert not request.pronunciation.specified


def test_request_bridge_supports_readio_without_retention_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = ProjectPaths.for_variant(tmp_path / "book.ttsforge", "piper-key")

    @dataclass(frozen=True)
    class LegacyRenderRequest:
        source: Path
        profile: Path

    resolved = LegacyRenderRequest(source=tmp_path / "book.epub", profile=paths.profile)
    monkeypatch.setattr(
        backend_module.readio_api,
        "load_render_intent",
        lambda path: object(),
    )
    monkeypatch.setattr(
        backend_module.readio_api,
        "render_request_from_intent",
        lambda *args, **kwargs: resolved,
    )
    backend = ReadioBackend(app=cast(Readio, object()))
    request = AudiobookRequest(source=tmp_path / "book.epub")

    assert backend.request_from_intent(paths, request) is resolved
    with pytest.raises(InputValidationError, match="does not support audio retention"):
        backend.request_from_intent(
            paths, AudiobookRequest(source=request.source, retention_policy="final")
        )


def test_request_bridge_uses_persisted_intent_and_runtime_controls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = ProjectPaths.for_variant(tmp_path / "book.ttsforge", "piper-key")
    intent = cast(RenderIntent, object())
    request = AudiobookRequest(
        source=tmp_path / "book.epub",
        rebuild_from="render",
        replace_output=True,
        new_variant=True,
        retention_policy="rendered",
    )

    @dataclass(frozen=True)
    class RetentionRenderRequest(RenderRequest):
        retention_policy: str = "all"

    resolved = RetentionRenderRequest(
        source=tmp_path / "book.epub",
        profile=paths.profile,
    )
    calls: list[tuple[str, object]] = []
    api = backend_module.readio_api
    monkeypatch.setattr(api, "load_render_intent", lambda path: intent)

    def render_request_from_intent(
        value: RenderIntent, **kwargs: object
    ) -> RenderRequest:
        calls.append(("request", (value, kwargs)))
        return resolved

    monkeypatch.setattr(api, "render_request_from_intent", render_request_from_intent)
    backend = ReadioBackend(app=cast(Readio, object()))

    converted = backend.request_from_intent(paths, request)
    assert converted.source == resolved.source
    assert converted.profile == resolved.profile
    assert converted.retention_policy == "rendered"
    assert calls == [
        (
            "request",
            (
                intent,
                {
                    "source": request.source,
                    "bundle": paths.bundle,
                    "profile": paths.profile,
                    "rebuild_from": "render",
                    "replace_output": True,
                },
            ),
        )
    ]


def test_inspect_and_render_map_public_gateway_results() -> None:
    request = cast(RenderRequest, object())
    blocker = SimpleNamespace(
        code="missing_runtime",
        message="Engine runtime is unavailable.",
        owner="voicerender",
        recoverable=True,
        suggested_action="Install the selected engine runtime.",
    )
    step = SimpleNamespace(
        inputs=(
            SimpleNamespace(
                kind="source",
                owner="readio",
                path=Path("book.epub"),
                identity="source-id",
                state="complete",
            ),
        ),
        outputs=(
            SimpleNamespace(
                kind="rendered_audio",
                owner="voicerender",
                path=Path("book.ssmd-bundle/render.wav"),
                identity="render-id",
                state="complete",
            ),
        ),
        stage="render",
        package="voicerender",
        action="blocked",
        selector="book",
        reason="Engine runtime is unavailable.",
        state="blocked",
        reason_code="engine_unavailable",
        force=True,
        blockers=(blocker,),
    )
    plan = SimpleNamespace(
        source=Path("book.epub"),
        workspace=Path("book.ssmd-bundle"),
        workspace_mode="bundle",
        output=Path("book.m4b"),
        steps=(step,),
        warnings=("warning",),
        variant="specialist-variant",
        executable=False,
    )
    report = SimpleNamespace(
        stages=(
            SimpleNamespace(
                stage="render",
                package="voicerender",
                action="run",
                state_before="missing",
                state_after="ready",
                elapsed_seconds=2.5,
                reason_code="artifact_missing",
            ),
        ),
        specialist_versions={"voicerender": "0.6.8"},
        elapsed_seconds=3.0,
    )
    result = SimpleNamespace(
        output=Path("book.m4b"),
        workspace=Path("book.ssmd-bundle"),
        workspace_mode="bundle",
        executed_stages=("compose",),
        reused_stages=("render",),
        warnings=("warning",),
        variant="specialist-variant",
        report=report,
    )
    calls: list[tuple[str, object]] = []

    events: list[ApplicationEvent] = []
    event = WorkflowEvent(
        stage="render",
        kind="stage.progress",
        package="voicerender",
        selector="chapter-2",
        current=2,
        total=3,
        message="Rendering chapter",
        elapsed_seconds=1.5,
        details={"attempt": 1},
    )

    def inspect(value: RenderRequest) -> object:
        calls.append(("inspect", value))
        return plan

    def render(
        value: RenderRequest, *, on_progress=None, include_report=False
    ) -> object:
        calls.append(("render", (value, on_progress, include_report)))
        assert on_progress is not None
        on_progress(event)
        return result

    backend = ReadioBackend(
        app=cast(Readio, SimpleNamespace(inspect=inspect, render=render))
    )

    workflow = backend.inspect(request)
    assert workflow.steps[0].inputs == (
        WorkflowArtifactView(
            kind="source",
            owner="readio",
            path=Path("book.epub"),
            identity="source-id",
            state="complete",
        ),
    )
    assert workflow.steps[0].outputs == (
        WorkflowArtifactView(
            kind="rendered_audio",
            owner="voicerender",
            path=Path("book.ssmd-bundle/render.wav"),
            identity="render-id",
            state="complete",
        ),
    )
    serialized = json_value(workflow)
    assert isinstance(serialized, dict)
    serialized_steps = serialized["steps"]
    assert isinstance(serialized_steps, list)
    assert isinstance(serialized_steps[0], dict)
    assert "inputs" not in serialized_steps[0]
    assert "outputs" not in serialized_steps[0]
    conversion = backend.render(request, on_progress=events.append)

    assert workflow.steps[0].stage == "render"
    assert workflow.steps[0].reason_code == "engine_unavailable"
    assert workflow.steps[0].force is True
    assert workflow.steps[0].blockers[0].code == "missing_runtime"
    assert workflow.executable is False
    assert workflow.variant == "specialist-variant"
    assert conversion.variant == "specialist-variant"
    assert conversion.execution is not None
    assert conversion.execution.stages[0].state_after == "ready"
    assert conversion.execution.stages[0].reason_code == "artifact_missing"
    assert conversion.execution.specialist_versions == {"voicerender": "0.6.8"}
    assert workflow.warnings == ("warning",)
    assert conversion.executed_stages == ("compose",)
    assert conversion.reused_stages == ("render",)
    assert calls[0] == ("inspect", request)
    assert calls[1][0] == "render"
    assert calls[1][1][0] is request
    assert callable(calls[1][1][1])
    assert calls[1][1][2] is True
    assert events == [
        ApplicationEvent(
            stage="render",
            kind="stage.progress",
            message="Rendering chapter",
            package="voicerender",
            selector="chapter-2",
            current=2,
            total=3,
            elapsed_seconds=1.5,
            details={"attempt": 1},
        )
    ]


def test_render_reports_cleanup_progress_after_export_is_reused() -> None:
    request = RenderRequest(
        source=Path("book.epub"),
        profile=Path("narrator.renderprofile.toml"),
        retention_policy="final",
    )
    export_event = WorkflowEvent(stage="export", kind="stage.reused")
    result = SimpleNamespace(
        output=Path("book.m4b"),
        workspace=Path("book.ssmd-bundle"),
        workspace_mode="bundle",
        executed_stages=(),
        reused_stages=("export",),
        warnings=(),
        variant="variant-a",
        report=None,
        retention={"policy": "final", "status": "completed", "bytes_unlinked": 1024},
    )

    def render(
        value: RenderRequest, *, on_progress=None, include_report=False
    ) -> object:
        assert value is request
        assert include_report is True
        on_progress(export_event)
        return result

    backend = ReadioBackend(app=cast(Readio, SimpleNamespace(render=render)))
    events: list[ApplicationEvent] = []

    converted = backend.render(request, on_progress=events.append)

    assert [event.stage for event in events] == ["export", "cleanup", "cleanup"]
    assert [event.kind for event in events] == [
        "stage.reused",
        "stage.started",
        "stage.completed",
    ]
    assert converted.retention == result.retention


def test_normalize_workflow_error_retains_public_stage_context() -> None:
    details = {
        "specialist_code": "synthesis.backend_error",
        "specialist_error_type": "EngineBackendError",
        "specialist_error_message": "The synthesis backend rejected rendered audio.",
        "error_engine": "kokoro",
        "error_segment_number": 29,
        "error_segment_id": "speech-29",
        "chapter_source_number": 10,
        "chapter_id": "chapter-10",
        "render_diagnostics": "/tmp/render-diagnostics.json",
        "error_root_cause_type": "ValueError",
        "error_root_cause_message": "PCM peak exceeds 1.0.",
    }
    error = WorkflowStageError(
        "render",
        "Engine returned invalid rendered speech.",
        package="voicerender",
        selector="speech 29",
        code="stage_failed",
        cause=RuntimeError("invalid sample"),
        details=details,
    )

    normalized = backend_module.normalize_readio_error(error)

    assert isinstance(normalized, WorkflowFailureError)
    assert normalized.category == "render-stage failure"
    assert normalized.stage == "render"
    assert normalized.package == "voicerender"
    assert normalized.selector == "speech 29"
    assert normalized.code == "stage_failed"
    assert normalized.details == details


def test_readio_error_codes_map_to_stable_categories() -> None:
    api = backend_module.readio_api
    errors = (
        (
            api.WorkflowResolutionError("invalid request"),
            "invalid_request",
            "configuration / setup invalid",
        ),
        (
            api.OutputCollisionError("output exists"),
            "output_exists",
            "output collision",
        ),
        (
            api.WorkflowStateError("unsafe state"),
            "unsafe_workflow_state",
            "workflow preflight failure",
        ),
        (
            api.WorkflowReplanError("replan failed"),
            "workflow_replan_failed",
            "workflow preflight failure",
        ),
        (
            api.WorkflowCancelledError(),
            "cancellation_requested",
            "cancelled",
        ),
    )

    for error, expected_code, expected_category in errors:
        normalized = backend_module.normalize_readio_error(error)

        assert normalized is not None
        assert normalized.code == expected_code
        assert normalized.category == expected_category


def test_render_failure_reports_persisted_setup_paths() -> None:
    profile = Path("book.ttsforge/narrator.renderprofile.toml")
    request = RenderRequest(source=Path("book.epub"), profile=profile)

    def render(
        value: RenderRequest, *, on_progress=None, include_report=False
    ) -> object:
        raise WorkflowStageError(
            "render",
            "The engine runtime is unavailable.",
            package="voicerender",
            cause=RuntimeError("missing runtime"),
        )

    backend = ReadioBackend(
        app=cast(Readio, SimpleNamespace(inspect=lambda value: None, render=render))
    )

    with pytest.raises(WorkflowFailureError) as raised:
        backend.render(request)

    assert raised.value.category == "render-stage failure"
    assert raised.value.details["saved_setup"] == {
        "project": str(profile.parent),
        "intent": str(profile.parent / "render.readio.toml"),
        "profile": str(profile),
    }


def test_retention_backend_uses_public_scoped_readio_apis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    workspace = tmp_path / "book.ssmd-bundle"
    final_output = tmp_path / "book.m4b"
    composition = CompositionOptions(
        renderplan_root=tmp_path / "renderplan",
        voicerender_root=tmp_path / "voicerender",
        output_root=tmp_path / "audiocompose",
    )
    render_request = RenderRequest(
        source=source,
        profile=tmp_path / "profile.toml",
        chapters="1",
        bundle=workspace,
        variant="narrator",
        output=final_output,
        format="m4b",
        voice_render=VoiceRenderOptions(speech="1"),
        composition=composition,
        export=ExportOptions(metadata={"title": "Book"}, cover=tmp_path / "cover.jpg"),
    )
    receipt = SimpleNamespace(
        to_dict=lambda: {"verified": True, "output": str(final_output)}
    )
    storage = SimpleNamespace(
        to_dict=lambda: {"artifact_count": 1, "reclaimable_bytes": 12}
    )
    plan = SimpleNamespace(to_dict=lambda: {"policy": "final"})
    cleanup = SimpleNamespace(to_dict=lambda: {"status": "completed"})
    observed: list[tuple[str, object, object | None]] = []

    def inspect_audio_storage(request: RenderRequest) -> tuple[object, object]:
        observed.append(("inspect", request, None))
        return receipt, storage

    def plan_audio_cleanup(request: RenderRequest, policy: str) -> object:
        observed.append(("plan", request, policy))
        return plan

    app = SimpleNamespace(
        inspect_audio_storage=inspect_audio_storage,
        plan_audio_cleanup=plan_audio_cleanup,
    )
    backend = ReadioBackend(app=cast(Readio, app))
    monkeypatch.setattr(
        backend,
        "request_from_intent",
        lambda _paths, _request: render_request,
    )
    monkeypatch.setattr(
        backend_module.readio_api,
        "execute_cleanup",
        lambda selected: cleanup if selected is plan else None,
    )

    paths = ProjectPaths.for_root(tmp_path / "project")
    request = AudiobookRequest(source=source)
    inspection = backend.inspect_audio_storage(paths, request)
    selected_plan = backend.plan_audio_cleanup(paths, request, "final")
    result = backend.execute_audio_cleanup(selected_plan)

    assert inspection["final_output"] == {
        "verified": True,
        "output": str(final_output),
    }
    assert inspection["storage"] == {"artifact_count": 1, "reclaimable_bytes": 12}
    assert observed == [
        ("inspect", render_request, None),
        ("plan", render_request, "final"),
    ]
    assert result.to_dict() == {"status": "completed"}
