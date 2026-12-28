from __future__ import annotations

from importlib.machinery import ModuleSpec
from typing import Any

import pytest

from ttsforge.application.catalog import (
    EngineChoiceView,
    TargetChoiceView,
    VoiceChoiceView,
)
from ttsforge.application.errors import InputValidationError, WorkflowFailureError
from ttsforge.application.models import EngineModelView, ModelState, SpacyModelView
from ttsforge.runtime.audiobook_diagnostics import audiobook_diagnostics


def _inventory() -> dict[str, object]:
    return {
        "python": {"version": "3.13.2"},
        "platform": {"os": "linux", "arch": "x86_64"},
        "distributions": {
            "ttsforge": "0.6.0",
            "readio": "0.6.17",
            "audioexport": "0.1.10",
            "voicerender": "0.2.19",
        },
        "tools": {
            "ffmpeg": {"available": True, "version": "ffmpeg 8"},
            "ffprobe": {"available": True, "version": "ffprobe 8"},
        },
        "accelerators": {"cuda": {"state": "unknown"}},
    }


def _engine(engine_id: str) -> EngineChoiceView:
    return EngineChoiceView(engine_id, "1.0", True, True, ("named_voices",))


def _target(
    target_id: str, *, runtime_available: bool = True, reference_only: bool = False
) -> TargetChoiceView:
    return TargetChoiceView(
        id=target_id,
        languages=("en-US",),
        status="ready" if runtime_available else "missing",
        runtime_available=runtime_available,
        default_voice=None if reference_only else "voice-a",
        voice_count=0 if reference_only else 1,
        qualities=(),
        voice_mode="reference" if reference_only else "named",
        sample_rate=24000,
        features=(),
        reference_only=reference_only,
    )


def _voice(voice_id: str = "voice-a") -> VoiceChoiceView:
    return VoiceChoiceView(
        id=voice_id,
        language="en-US",
        locale="en-US",
        language_label="English",
        gender="unknown",
        default=True,
        runtime_available=True,
    )


def _model(
    engine: str,
    target: str,
    *,
    installed: bool = True,
    state: ModelState = "ready",
) -> EngineModelView:
    return EngineModelView(
        engine=engine,
        target=target,
        quality=None,
        language="en-US",
        label=target,
        installed=installed,
        available=True,
        state=state,
        local_version="1" if installed else None,
        available_version="1",
        update_state="current",
        bytes_installed=None,
        bytes_download=None,
        storage_id=None,
        installable=True,
        updatable=False,
        removable=True,
        verifiable=True,
        reason=None,
    )


class FakeCatalog:
    def __init__(
        self,
        engines: tuple[EngineChoiceView, ...] = (),
        targets: dict[str, tuple[TargetChoiceView, ...]] | None = None,
        voices: dict[tuple[str, str], tuple[VoiceChoiceView, ...]] | None = None,
    ) -> None:
        self.engine_rows = engines
        self.target_rows = targets or {}
        self.voice_rows = voices or {}
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.fail_engines = False
        self.timeout_engines = False
        self.fail_targets: set[str] = set()
        self.fail_voices: set[tuple[str, str]] = set()
        self.fail_spacy = False

    def engines(self) -> tuple[EngineChoiceView, ...]:
        self.calls.append(("engines", {}))
        if self.timeout_engines:
            raise TimeoutError("private timeout detail")
        if self.fail_engines:
            raise WorkflowFailureError(
                "private catalog detail", category="catalog failure"
            )
        return self.engine_rows

    def targets(
        self,
        *,
        engine: str,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[TargetChoiceView, ...]:
        self.calls.append(
            (
                "targets",
                {
                    "engine": engine,
                    "language": language,
                    "offline": offline,
                    "refresh": refresh,
                },
            )
        )
        if engine in self.fail_targets:
            raise WorkflowFailureError(
                "private target detail", category="catalog failure"
            )
        return self.target_rows.get(engine, ())

    def voices(
        self,
        *,
        engine: str | None = None,
        target: str | None = None,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[VoiceChoiceView, ...]:
        key = (engine or "", target or "")
        self.calls.append(
            (
                "voices",
                {
                    "engine": engine,
                    "target": target,
                    "language": language,
                    "offline": offline,
                    "refresh": refresh,
                },
            )
        )
        if key in self.fail_voices:
            raise WorkflowFailureError(
                "private voice detail", category="catalog failure"
            )
        return self.voice_rows.get(key, ())

    def spacy_models(self, language: str) -> tuple[SpacyModelView, ...]:
        self.calls.append(("spacy_models", {"language": language}))
        if self.fail_spacy:
            raise WorkflowFailureError(
                "private spaCy detail", category="catalog failure"
            )
        return ()


class FakeResources:
    def __init__(
        self, models: dict[str, tuple[EngineModelView, ...]] | None = None
    ) -> None:
        self.model_rows = models or {}
        self.calls: list[dict[str, object]] = []
        self.fail_engines: set[str] = set()

    def models(
        self,
        *,
        engine: str,
        language: str | None = None,
        installed: bool | None = None,
        available: bool = False,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[EngineModelView, ...]:
        self.calls.append(
            {
                "engine": engine,
                "language": language,
                "installed": installed,
                "available": available,
                "offline": offline,
                "refresh": refresh,
            }
        )
        if engine in self.fail_engines:
            raise WorkflowFailureError(
                "private model detail", category="resource failure"
            )
        return self.model_rows.get(engine, ())


def _check(report: Any, check_id: str) -> Any:
    return next(check for check in report.checks if check.id == check_id)


def test_ready_report_uses_one_coherent_offline_candidate_and_optional_uv() -> None:
    first_engine = _engine("engine-a")
    second_engine = _engine("engine-b")
    first_target = _target("target-a")
    second_target = _target("target-b")
    catalog = FakeCatalog(
        engines=(first_engine, second_engine),
        targets={"engine-a": (first_target,), "engine-b": (second_target,)},
        voices={("engine-b", "target-b"): (_voice("voice-b"),)},
    )
    resources = FakeResources(
        {
            "engine-a": (_model("engine-a", "target-a"),),
            "engine-b": (_model("engine-b", "target-b"),),
        }
    )

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.schema == "ttsforge-audiobook-doctor"
    assert report.version == 1
    assert report.inspection_ready is True
    assert report.render_prerequisites == "ready"
    assert report.synthesis_verified is False
    assert "engine-b:target-b" in _check(report, "engine-target").message
    assert "engine-b:target-b" in _check(report, "voice-catalog").message
    assert "engine-b:target-b" in _check(report, "model-resources").message
    assert _check(report, "model-resources").status == "pass"
    assert _check(report, "tool-uv").status == "info"

    assert all(
        call[1]["offline"] is True for call in catalog.calls if call[0] != "engines"
    )
    assert all(call["offline"] is True for call in resources.calls)
    assert all(call["refresh"] is False for call in resources.calls)


def test_candidates_are_not_combined_for_readiness() -> None:
    engine_a = _engine("engine-a")
    engine_b = _engine("engine-b")
    target_a = _target("target-a")
    target_b = _target("target-b")
    catalog = FakeCatalog(
        engines=(engine_a, engine_b),
        targets={"engine-a": (target_a,), "engine-b": (target_b,)},
        voices={("engine-b", "target-b"): (_voice("voice-b"),)},
    )
    resources = FakeResources(
        {
            "engine-a": (_model("engine-a", "target-a"),),
            "engine-b": (),
        }
    )

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "unknown"
    assert _check(report, "voice-catalog").status == "pass"
    assert _check(report, "model-resources").status == "unknown"


def test_known_missing_model_blocks_render_readiness() -> None:
    engine = _engine("engine-a")
    target = _target("target-a")
    catalog = FakeCatalog(
        engines=(engine,),
        targets={"engine-a": (target,)},
        voices={("engine-a", "target-a"): (_voice(),)},
    )
    resources = FakeResources(
        {
            "engine-a": (
                _model("engine-a", "target-a", installed=False, state="missing"),
            )
        }
    )

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "action_required"
    assert _check(report, "model-resources").status == "error"
    assert report.synthesis_verified is False


def test_kokoro_requires_onnxruntime_before_reporting_ready(monkeypatch) -> None:
    monkeypatch.setattr(
        "ttsforge.runtime.audiobook_diagnostics.find_spec", lambda _: None
    )
    engine = _engine("kokoro")
    target = _target("v1.0")
    catalog = FakeCatalog(
        engines=(engine,),
        targets={"kokoro": (target,)},
        voices={("kokoro", "v1.0"): (_voice(),)},
    )
    resources = FakeResources({"kokoro": (_model("kokoro", "v1.0"),)})

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "action_required"
    assert _check(report, "engine-backend").status == "error"
    assert "onnxvoice[cpu]" in (_check(report, "engine-backend").remediation or "")
    assert report.synthesis_verified is False


def test_kokoro_backend_presence_does_not_verify_synthesis(monkeypatch) -> None:
    monkeypatch.setattr(
        "ttsforge.runtime.audiobook_diagnostics.find_spec",
        lambda _: ModuleSpec("onnxruntime", None),
    )
    engine = _engine("kokoro")
    target = _target("v1.0")
    catalog = FakeCatalog(
        engines=(engine,),
        targets={"kokoro": (target,)},
        voices={("kokoro", "v1.0"): (_voice(),)},
    )
    resources = FakeResources({"kokoro": (_model("kokoro", "v1.0"),)})

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "ready"
    assert _check(report, "engine-backend").status == "pass"
    assert report.synthesis_verified is False


def test_unknown_model_inventory_is_not_reported_ready() -> None:
    engine = _engine("engine-a")
    target = _target("target-a")
    catalog = FakeCatalog(
        engines=(engine,),
        targets={"engine-a": (target,)},
        voices={("engine-a", "target-a"): (_voice(),)},
    )
    resources = FakeResources()
    resources.fail_engines.add("engine-a")

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "unknown"
    assert _check(report, "model-resources").status == "unknown"


def test_partial_engine_failure_does_not_hide_another_coherent_candidate() -> None:
    engine_a = _engine("engine-a")
    engine_b = _engine("engine-b")
    target_b = _target("target-b")
    catalog = FakeCatalog(
        engines=(engine_a, engine_b),
        targets={"engine-b": (target_b,)},
        voices={("engine-b", "target-b"): (_voice("voice-b"),)},
    )
    catalog.fail_targets.add("engine-a")
    resources = FakeResources({"engine-b": (_model("engine-b", "target-b"),)})

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "ready"
    assert "engine-b:target-b" in _check(report, "engine-target").message
    assert _check(report, "voice-catalog").status == "pass"


def test_base_install_is_inspectable_without_engine_or_uv() -> None:
    catalog = FakeCatalog()
    resources = FakeResources()

    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.inspection_ready is True
    assert report.render_prerequisites == "action_required"
    assert _check(report, "engine-catalog").status == "error"
    assert _check(report, "tool-uv").status == "info"
    assert resources.calls == []


@pytest.mark.parametrize("missing_tool", ["ffmpeg", "ffprobe"])
def test_each_missing_media_tool_is_reported_independently(missing_tool: str) -> None:
    inventory = _inventory()
    tools = inventory["tools"]
    assert isinstance(tools, dict)
    tools[missing_tool] = {"available": False, "version": None}

    report = audiobook_diagnostics(FakeCatalog(), FakeResources(), inventory=inventory)

    other_tool = "ffprobe" if missing_tool == "ffmpeg" else "ffmpeg"
    assert _check(report, f"tool-{missing_tool}").status == "error"
    assert _check(report, f"tool-{other_tool}").status == "pass"


def test_catalog_failures_are_independent_and_redacted() -> None:
    catalog = FakeCatalog()
    catalog.fail_engines = True
    inventory = _inventory()
    tools = inventory["tools"]
    assert isinstance(tools, dict)
    tools["ffmpeg"] = {"available": False, "version": None}

    report = audiobook_diagnostics(catalog, FakeResources(), inventory=inventory)

    assert report.inspection_ready is False
    assert report.render_prerequisites == "action_required"
    assert _check(report, "tool-ffmpeg").status == "error"
    assert _check(report, "tool-ffprobe").status == "pass"
    assert _check(report, "readio-api").status == "unknown"
    assert _check(report, "engine-catalog").status == "unknown"
    assert "private" not in repr(report)


def test_catalog_timeout_is_unknown_and_redacted() -> None:
    catalog = FakeCatalog()
    catalog.timeout_engines = True

    report = audiobook_diagnostics(catalog, FakeResources(), inventory=_inventory())

    assert report.render_prerequisites == "unknown"
    assert _check(report, "readio-api").status == "unknown"
    assert _check(report, "engine-catalog").status == "unknown"
    assert "private timeout detail" not in repr(report)


def test_reference_only_target_requires_user_inputs_and_does_not_invent_voice() -> None:
    engine = _engine("engine-a")
    target = _target("reference-target", reference_only=True)
    catalog = FakeCatalog(engines=(engine,), targets={"engine-a": (target,)})

    report = audiobook_diagnostics(catalog, FakeResources(), inventory=_inventory())

    assert report.render_prerequisites == "action_required"
    assert _check(report, "voice-catalog").status == "error"
    assert "reference audio" in _check(report, "voice-catalog").message
    assert not any(call[0] == "voices" for call in catalog.calls)


def test_target_without_engine_and_empty_selectors_are_invalid() -> None:
    catalog = FakeCatalog()
    resources = FakeResources()

    with pytest.raises(InputValidationError, match="requires an engine"):
        audiobook_diagnostics(
            catalog, resources, inventory=_inventory(), target="target-a"
        )
    with pytest.raises(InputValidationError, match="cannot be empty"):
        audiobook_diagnostics(catalog, resources, inventory=_inventory(), engine=" ")


def test_language_is_not_defaulted_and_offline_flags_are_forwarded() -> None:
    engine = _engine("engine-a")
    target = _target("target-a")
    catalog = FakeCatalog(
        engines=(engine,),
        targets={"engine-a": (target,)},
        voices={("engine-a", "target-a"): (_voice(),)},
    )

    resources = FakeResources({"engine-a": (_model("engine-a", "target-a"),)})
    report = audiobook_diagnostics(catalog, resources, inventory=_inventory())

    assert report.render_prerequisites == "ready"
    assert all(
        call[1]["language"] is None for call in catalog.calls if call[0] == "targets"
    )
    assert all(call["language"] is None for call in resources.calls)
    assert all(call["offline"] is True for call in resources.calls)
    assert {name for name, _ in catalog.calls} <= {"engines", "targets", "voices"}
