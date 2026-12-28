"""Read-only audiobook prerequisite diagnostics built on public adapters."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib.util import find_spec
from typing import Literal, Protocol, cast

from ..application.catalog import EngineChoiceView, TargetChoiceView, VoiceChoiceView
from ..application.errors import InputValidationError, WorkflowFailureError
from ..application.models import EngineModelView, SpacyModelView
from .diagnostics import runtime_doctor, runtime_status

DiagnosticStatus = Literal["pass", "error", "warning", "info", "unknown", "skipped"]
Readiness = Literal["ready", "action_required", "unknown"]
_CATALOG_ERRORS = (
    WorkflowFailureError,
    ImportError,
    AttributeError,
    TypeError,
    ValueError,
    RuntimeError,
    OSError,
    KeyError,
)


@dataclass(frozen=True, slots=True)
class AudiobookDiagnosticCheck:
    id: str
    status: DiagnosticStatus
    message: str
    remediation: str | None = None


@dataclass(frozen=True, slots=True)
class AudiobookDiagnosticReport:
    schema: Literal["ttsforge-audiobook-doctor"]
    version: Literal[1]
    inspection_ready: bool
    render_prerequisites: Readiness
    synthesis_verified: Literal[False]
    checks: tuple[AudiobookDiagnosticCheck, ...]


class DiagnosticCatalog(Protocol):
    def engines(self) -> tuple[EngineChoiceView, ...]: ...

    def targets(
        self,
        *,
        engine: str,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[TargetChoiceView, ...]: ...

    def voices(
        self,
        *,
        engine: str | None = None,
        target: str | None = None,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[VoiceChoiceView, ...]: ...

    def spacy_models(self, language: str) -> tuple[SpacyModelView, ...]: ...


class DiagnosticResources(Protocol):
    def models(
        self,
        *,
        engine: str,
        language: str | None = None,
        installed: bool | None = None,
        available: bool = False,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[EngineModelView, ...]: ...


@dataclass(frozen=True, slots=True)
class _Candidate:
    engine: EngineChoiceView
    target: TargetChoiceView
    voice_status: DiagnosticStatus
    voice_message: str
    resource_status: DiagnosticStatus
    resource_message: str

    @property
    def voice_ready(self) -> bool:
        return self.target.runtime_available and self.voice_status == "pass"

    @property
    def ready(self) -> bool:
        return self.voice_ready and self.resource_status in {"pass", "info"}


def audiobook_diagnostics(
    catalog: DiagnosticCatalog,
    resources: DiagnosticResources,
    *,
    inventory: dict[str, object] | None = None,
    engine: str | None = None,
    target: str | None = None,
    language: str | None = None,
) -> AudiobookDiagnosticReport:
    """Assess local prerequisites without loading or installing synthesis assets."""
    engine = _selector("engine", engine)
    target = _selector("target", target)
    language = _selector("language", language)
    if target is not None and engine is None:
        raise InputValidationError("A target selector requires an engine selector.")

    observed = inventory if inventory is not None else runtime_status()
    checks = _runtime_checks(observed)
    checks.extend(
        (
            _distribution_check(observed, "voicerender"),
            _tool_check(observed, "ffmpeg"),
            _tool_check(observed, "ffprobe"),
            _optional_uv_check(observed),
            _accelerator_check(observed),
        )
    )

    try:
        engines = catalog.engines()
    except _CATALOG_ERRORS:
        checks.extend(
            (
                _check(
                    "readio-api",
                    "unknown",
                    "Readio's public catalog could not be inspected.",
                    "Check the Readio installation and rerun the diagnostic.",
                ),
                _check(
                    "engine-catalog",
                    "unknown",
                    "The installed synthesis integrations could not be determined.",
                    "Check Readio integration and rerun the diagnostic.",
                ),
                _check(
                    "engine-target", "skipped", "Engine targets were not inspected."
                ),
                _check(
                    "voice-catalog", "skipped", "Voice availability was not inspected."
                ),
                _check(
                    "model-resources", "skipped", "Model resources were not inspected."
                ),
            )
        )
        checks.append(_spacy_check(catalog, language))
        return _report(checks)

    checks.append(
        _check(
            "readio-api",
            "pass",
            "Readio catalog responded; source inspection and synthesis were not run.",
        )
    )
    selected_engines = _select_engines(engines, engine)
    if not selected_engines:
        message = (
            f"The selected engine {engine!r} is not installed and runnable."
            if engine is not None
            else "No installed runnable synthesis integration was discovered."
        )
        checks.extend(
            (
                _check(
                    "engine-catalog",
                    "error",
                    message,
                    "Install a supported synthesis integration in this environment.",
                ),
                _check(
                    "engine-target", "skipped", "Engine targets were not inspected."
                ),
                _check(
                    "voice-catalog", "skipped", "Voice availability was not inspected."
                ),
                _check(
                    "model-resources", "skipped", "Model resources were not inspected."
                ),
            )
        )
        checks.append(_spacy_check(catalog, language))
        return _report(checks)

    checks.append(
        _check(
            "engine-catalog",
            "pass",
            "At least one selected synthesis integration is installed and runnable.",
        )
    )
    targets, target_failures = _discover_targets(
        catalog, selected_engines, language=language, target=target
    )
    models_by_engine = _discover_models(
        resources, selected_engines, targets, language=language
    )
    candidates = _assess_candidates(catalog, targets, models_by_engine, language)
    checks.append(
        _target_check(
            targets,
            target_failures,
            candidates,
            engine=engine,
            target=target,
        )
    )
    checks.append(_voice_check(candidates, targets, target_failures))
    checks.append(_model_check(candidates))
    checks.append(_engine_backend_check(selected_engines, candidates))
    checks.append(_spacy_check(catalog, language))
    return _report(checks, candidates=candidates)


def _selector(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise InputValidationError(f"The {name} selector cannot be empty.")
    return value.strip()


def _runtime_checks(inventory: dict[str, object]) -> list[AudiobookDiagnosticCheck]:
    report = runtime_doctor(inventory)
    raw_checks = cast(list[dict[str, object]], report["checks"])
    checks_by_id = {str(item["id"]): item for item in raw_checks}
    check_ids = (
        "python-version",
        "host-platform",
        "distribution-ttsforge",
        "distribution-readio",
        "distribution-audioexport",
    )
    checks: list[AudiobookDiagnosticCheck] = []
    for check_id in check_ids:
        raw = checks_by_id.get(check_id)
        if raw is None:
            checks.append(
                _check(
                    check_id,
                    "unknown",
                    "The runtime observation omitted this prerequisite check.",
                )
            )
        else:
            checks.append(_project_runtime_check(raw))
    return checks


def _project_runtime_check(raw: dict[str, object]) -> AudiobookDiagnosticCheck:
    status = cast(DiagnosticStatus, str(raw["status"]))
    remediation = raw.get("remediation")
    return _check(
        str(raw["id"]),
        status,
        str(raw["message"]),
        remediation if isinstance(remediation, str) else None,
    )


def _distribution_check(
    inventory: Mapping[str, object], distribution: str
) -> AudiobookDiagnosticCheck:
    distributions = cast(dict[str, str], inventory.get("distributions", {}))
    version = distributions.get(distribution)
    if version is None:
        return _check(
            f"distribution-{distribution}",
            "error",
            f"The {distribution} distribution is not installed.",
            "Install a supported TTSForge runtime in this environment.",
        )
    message = f"{distribution} {version} is installed."
    return _check(f"distribution-{distribution}", "pass", message)


def _tool_check(
    inventory: Mapping[str, object], tool_name: str
) -> AudiobookDiagnosticCheck:
    tools = cast(dict[str, dict[str, object]], inventory.get("tools", {}))
    tool = tools.get(tool_name)
    if tool is None or tool.get("available") is not True:
        return _check(
            f"tool-{tool_name}",
            "error",
            f"{tool_name} is unavailable or did not return version information.",
            f"Install {tool_name} and make it available on PATH.",
        )
    return _check(
        f"tool-{tool_name}", "pass", f"{tool_name} {tool.get('version')} is available."
    )


def _optional_uv_check(inventory: Mapping[str, object]) -> AudiobookDiagnosticCheck:
    tools = cast(dict[str, dict[str, object]], inventory.get("tools", {}))
    tool = tools.get("uv")
    if tool is not None and tool.get("available") is True:
        message = (
            f"{tool.get('version')} is available; uv is optional for ordinary use."
        )
    else:
        message = "uv was not found; it is optional for ordinary use."
    return _check("tool-uv", "info", message)


def _accelerator_check(inventory: Mapping[str, object]) -> AudiobookDiagnosticCheck:
    accelerators = cast(dict[str, object], inventory.get("accelerators", {}))
    cuda = cast(dict[str, object], accelerators.get("cuda", {}))
    state = cuda.get("state", "unknown")
    return _check(
        "accelerator",
        "info",
        f"CPU is available; CUDA state is {state}. Hardware support is not certified.",
    )


def _select_engines(
    engines: tuple[EngineChoiceView, ...], selected_engine: str | None
) -> tuple[EngineChoiceView, ...]:
    if selected_engine is not None:
        return tuple(
            item
            for item in engines
            if item.id == selected_engine and item.installed and item.runnable
        )
    return tuple(item for item in engines if item.installed and item.runnable)


def _discover_targets(
    catalog: DiagnosticCatalog,
    engines: tuple[EngineChoiceView, ...],
    *,
    language: str | None,
    target: str | None,
) -> tuple[list[tuple[EngineChoiceView, TargetChoiceView]], int]:
    discovered: list[tuple[EngineChoiceView, TargetChoiceView]] = []
    failures = 0
    for engine in engines:
        try:
            engine_targets = catalog.targets(
                engine=engine.id,
                language=language,
                offline=True,
                refresh=False,
            )
        except _CATALOG_ERRORS:
            failures += 1
            continue
        for candidate in engine_targets:
            if target is None or candidate.id == target:
                discovered.append((engine, candidate))
    return discovered, failures


def _discover_models(
    resources: DiagnosticResources,
    engines: tuple[EngineChoiceView, ...],
    targets: list[tuple[EngineChoiceView, TargetChoiceView]],
    *,
    language: str | None,
) -> dict[str, tuple[EngineModelView, ...] | None]:
    target_engine_ids = {owner.id for owner, _ in targets}
    models_by_engine: dict[str, tuple[EngineModelView, ...] | None] = {}
    for engine in engines:
        if engine.id not in target_engine_ids:
            continue
        try:
            models_by_engine[engine.id] = resources.models(
                engine=engine.id,
                language=language,
                installed=None,
                available=False,
                offline=True,
                refresh=False,
            )
        except _CATALOG_ERRORS:
            models_by_engine[engine.id] = None
    return models_by_engine


def _assess_candidates(
    catalog: DiagnosticCatalog,
    targets: list[tuple[EngineChoiceView, TargetChoiceView]],
    models_by_engine: dict[str, tuple[EngineModelView, ...] | None],
    language: str | None,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for engine, target in targets:
        voice_status, voice_message = _assess_voice(catalog, engine, target, language)
        resource_status, resource_message = _assess_resource(
            engine, target, models_by_engine
        )
        candidates.append(
            _Candidate(
                engine=engine,
                target=target,
                voice_status=voice_status,
                voice_message=voice_message,
                resource_status=resource_status,
                resource_message=resource_message,
            )
        )
    return candidates


def _assess_voice(
    catalog: DiagnosticCatalog,
    engine: EngineChoiceView,
    target: TargetChoiceView,
    language: str | None,
) -> tuple[DiagnosticStatus, str]:
    if not target.runtime_available:
        return (
            "skipped",
            f"Voice inventory skipped because {engine.id}:{target.id} is unavailable.",
        )
    if target.reference_only:
        message = (
            f"{engine.id}:{target.id} requires user-supplied reference audio; "
            "no named voice was assumed."
        )
        return "error", message
    try:
        voices = catalog.voices(
            engine=engine.id,
            target=target.id,
            language=language,
            offline=True,
            refresh=False,
        )
    except _CATALOG_ERRORS:
        message = (
            f"The offline voice catalog for {engine.id}:{target.id} "
            "could not be inspected."
        )
        return "unknown", message
    if any(voice.runtime_available for voice in voices):
        return (
            "pass",
            f"A runtime-available voice is listed for {engine.id}:{target.id}.",
        )
    return (
        "error",
        f"No runtime-available voice is listed for {engine.id}:{target.id}.",
    )


def _assess_resource(
    engine: EngineChoiceView,
    target: TargetChoiceView,
    models_by_engine: dict[str, tuple[EngineModelView, ...] | None],
) -> tuple[DiagnosticStatus, str]:
    if engine.id not in models_by_engine:
        return (
            "unknown",
            f"Model inventory for {engine.id}:{target.id} was not observed.",
        )
    model_records = models_by_engine[engine.id]
    if model_records is None:
        return (
            "unknown",
            f"Model resources for {engine.id}:{target.id} could not be inspected.",
        )
    matching = tuple(model for model in model_records if model.target == target.id)
    if not matching:
        message = (
            f"The offline model inventory has no entry for {engine.id}:{target.id}; "
            "separate asset requirements are unknown."
        )
        return "unknown", message
    if any(model.installed and model.state == "ready" for model in matching):
        return (
            "pass",
            f"A ready model resource is reported for {engine.id}:{target.id}.",
        )
    if any(model.state in {"unknown", "unavailable"} for model in matching):
        return "unknown", f"Model readiness for {engine.id}:{target.id} is unknown."
    return "error", f"No ready model resource is reported for {engine.id}:{target.id}."


def _target_check(
    targets: list[tuple[EngineChoiceView, TargetChoiceView]],
    failures: int,
    candidates: list[_Candidate],
    *,
    engine: str | None,
    target: str | None,
) -> AudiobookDiagnosticCheck:
    available = [(owner, item) for owner, item in targets if item.runtime_available]
    ready = next((item for item in candidates if item.ready), None)
    if ready is not None:
        message = (
            f"Runnable target {ready.engine.id}:{ready.target.id} "
            "is reported by the offline catalog."
        )
        return _check("engine-target", "pass", message)
    if available:
        owner, item = available[0]
        message = (
            f"Runnable target {owner.id}:{item.id} is reported by the offline catalog."
        )
        return _check("engine-target", "pass", message)
    if failures:
        return _check(
            "engine-target",
            "unknown",
            "One or more offline target catalogs could not be inspected.",
            "Check the integration catalog and rerun the diagnostic.",
        )
    if targets:
        message = (
            "The selected target is not reported as runtime-available."
            if target is not None
            else "No discovered target is reported as runtime-available."
        )
        return _check(
            "engine-target",
            "error",
            message,
            "Install the target's required runtime assets, then rerun the diagnostic.",
        )
    if target is not None:
        return _check(
            "engine-target",
            "error",
            f"The selected target {engine}:{target} is not in the offline catalog.",
            "Choose a target listed by the installed engine integration.",
        )
    return _check(
        "engine-target",
        "error",
        "No synthesis targets are available in the offline catalog.",
        "Install a supported target or synthesis integration.",
    )


def _voice_check(
    candidates: list[_Candidate],
    targets: list[tuple[EngineChoiceView, TargetChoiceView]],
    target_failures: int,
) -> AudiobookDiagnosticCheck:
    voice_ready = [item for item in candidates if item.voice_ready]
    if voice_ready:
        candidate = voice_ready[0]
        return _check("voice-catalog", "pass", candidate.voice_message)
    unknown = [
        item
        for item in candidates
        if item.target.runtime_available and item.voice_status == "unknown"
    ]
    if unknown or (target_failures and not targets):
        return _check(
            "voice-catalog",
            "unknown",
            "Voice availability could not be determined from the offline catalog.",
            "Check the engine integration catalog and rerun the diagnostic.",
        )
    blocked = [item for item in candidates if item.target.runtime_available]
    if blocked:
        return _check(
            "voice-catalog",
            "error",
            blocked[0].voice_message,
            "Select an available named voice or provide the reference inputs "
            "required by the target.",
        )
    return _check(
        "voice-catalog",
        "skipped",
        "No runtime-available target needs voice inspection.",
    )


def _model_check(candidates: list[_Candidate]) -> AudiobookDiagnosticCheck:
    coherent = [item for item in candidates if item.voice_ready]
    if any(item.resource_status == "pass" for item in coherent):
        candidate = next(item for item in coherent if item.resource_status == "pass")
        return _check("model-resources", "pass", candidate.resource_message)
    if any(item.resource_status == "info" for item in coherent):
        candidate = next(item for item in coherent if item.resource_status == "info")
        return _check("model-resources", "info", candidate.resource_message)
    if any(item.resource_status == "unknown" for item in coherent):
        return _check(
            "model-resources",
            "unknown",
            "Required model-resource readiness could not be determined "
            "from the offline inventory.",
            "Check the engine's public model inventory and rerun the diagnostic.",
        )
    if coherent:
        candidate = coherent[0]
        return _check(
            "model-resources",
            "error",
            candidate.resource_message,
            "Install or repair the model resource reported by the engine integration.",
        )
    if candidates:
        return _check(
            "model-resources",
            "skipped",
            "No coherent runtime-available target and voice combination was confirmed.",
        )
    return _check("model-resources", "skipped", "Model resources were not inspected.")


def _engine_backend_check(
    engines: tuple[EngineChoiceView, ...], candidates: list[_Candidate]
) -> AudiobookDiagnosticCheck:
    if not any(engine.id == "kokoro" for engine in engines):
        return _check(
            "engine-backend",
            "skipped",
            "No Kokoro backend check was needed.",
        )
    if any(item.engine.id != "kokoro" and item.ready for item in candidates):
        return _check(
            "engine-backend",
            "info",
            "A separate engine candidate is ready; the Kokoro backend "
            "does not block overall readiness.",
        )
    if find_spec("onnxruntime") is None:
        return _check(
            "engine-backend",
            "error",
            "The Kokoro integration is installed, but ONNX Runtime is missing.",
            "Install a compatible ONNX Runtime backend. For CPU, run "
            "`python -m pip install 'onnxvoice[cpu]'` in this environment.",
        )
    return _check(
        "engine-backend",
        "pass",
        "ONNX Runtime is installed for Kokoro; inference was not executed.",
    )


def _spacy_check(
    catalog: DiagnosticCatalog, language: str | None
) -> AudiobookDiagnosticCheck:
    if language is None:
        return _check(
            "spacy",
            "skipped",
            "Optional spaCy resources were not checked without a language selector.",
        )
    try:
        models = catalog.spacy_models(language)
    except _CATALOG_ERRORS:
        return _check(
            "spacy", "warning", "Optional spaCy resource status could not be inspected."
        )
    installed = tuple(model for model in models if model.installed)
    if installed:
        tiers = ", ".join(model.tier for model in installed)
        return _check(
            "spacy", "info", f"Optional installed spaCy tiers for {language}: {tiers}."
        )
    return _check(
        "spacy",
        "info",
        f"No optional spaCy model is reported as installed for {language}.",
    )


def _check(
    check_id: str,
    status: DiagnosticStatus,
    message: str,
    remediation: str | None = None,
) -> AudiobookDiagnosticCheck:
    return AudiobookDiagnosticCheck(check_id, status, message, remediation)


def _report(
    checks: list[AudiobookDiagnosticCheck],
    *,
    candidates: list[_Candidate] | None = None,
) -> AudiobookDiagnosticReport:
    by_id = {item.id: item for item in checks}
    inspection_ids = (
        "python-version",
        "host-platform",
        "distribution-ttsforge",
        "distribution-readio",
        "readio-api",
    )
    inspection_ready = all(
        by_id.get(check_id) is not None and by_id[check_id].status == "pass"
        for check_id in inspection_ids
    )
    required_ids = (
        "python-version",
        "host-platform",
        "distribution-ttsforge",
        "distribution-readio",
        "distribution-audioexport",
        "distribution-voicerender",
        "tool-ffmpeg",
        "tool-ffprobe",
        "readio-api",
        "engine-catalog",
        "engine-target",
        "voice-catalog",
        "model-resources",
        "engine-backend",
    )
    required = tuple(by_id[key] for key in required_ids if key in by_id)
    if any(item.status == "error" for item in required):
        readiness: Readiness = "action_required"
    elif any(item.status == "unknown" for item in required):
        readiness = "unknown"
    elif candidates and any(item.ready for item in candidates):
        readiness = "ready"
    else:
        readiness = "action_required"
    return AudiobookDiagnosticReport(
        schema="ttsforge-audiobook-doctor",
        version=1,
        inspection_ready=inspection_ready,
        render_prerequisites=readiness,
        synthesis_verified=False,
        checks=tuple(checks),
    )
