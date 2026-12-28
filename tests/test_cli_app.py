from __future__ import annotations

import json
from dataclasses import replace
from importlib import import_module
from io import StringIO
from pathlib import Path
from typing import ClassVar

import pytest
import readio.api as readio_api
from click import unstyle
from readio.api import WorkflowStageError
from rich.console import Console
from typer.testing import CliRunner

from ttsforge.application.errors import (
    InputValidationError,
    WorkflowFailureError,
)
from ttsforge.application.models import (
    AudiobookQcReport,
    AudiobookRequest,
    BookChapterView,
    BookInspectionView,
    ConversionResultView,
    InputOverrides,
    ProjectPaths,
    PronunciationSelection,
    QcFinding,
    SetupOrigins,
    SetupPreparation,
    SpacyModelView,
    WorkflowPlanView,
    WorkflowStepView,
)
from ttsforge.application.service import AudiobookApplicationService
from ttsforge.cli import app
from ttsforge.cli.interaction import InteractionMode

cli_app = import_module("ttsforge.cli.app")


class _Backend:
    def __init__(self) -> None:
        self.saved: dict[Path, AudiobookRequest] = {}
        self.calls: list[tuple[object, ...]] = []
        self.render_error: Exception | None = None
        self.render_request: tuple[ProjectPaths, AudiobookRequest] | None = None
        self.spacy_installed = True
        self.workflow_steps: tuple[WorkflowStepView, ...] = ()
        self.workflow_variant: str | None = None
        self.result_variant: str | None = None

    def inspect_source(self, source: Path) -> BookInspectionView:
        self.calls.append(("source", source))
        return BookInspectionView(
            source=source.resolve(),
            kind="book",
            title="Book title",
            author="Writer",
            language="en-US",
            chapters=(
                BookChapterView(1, "Opening", "c1", 100),
                BookChapterView(2, "Arrival", "c2", 200),
                BookChapterView(3, "Conflict", "c3", 300),
                BookChapterView(4, "Ending", "c4", 400),
            ),
        )

    def load_setup(self, paths: ProjectPaths) -> AudiobookRequest:
        self.calls.append(("load", paths.root))
        return self.saved[paths.root]

    def save_setup(self, paths: ProjectPaths, request: AudiobookRequest) -> None:
        self.calls.append(("save", paths.root, request))
        paths.intent.touch()
        paths.profile.touch()
        self.saved[paths.root] = request

    def request_from_intent(
        self, paths: ProjectPaths, request: AudiobookRequest
    ) -> object:
        self.calls.append(("request", paths.root, request))
        self.render_request = (paths, request)
        return paths, request

    def inspect(self, request: object) -> WorkflowPlanView:
        self.calls.append(("inspect", request))
        paths, selected = request  # type: ignore[misc]
        return WorkflowPlanView(
            source=selected.source,
            workspace=paths.bundle,
            workspace_mode="bundle",
            output=selected.output,
            steps=self.workflow_steps,
            variant=self.workflow_variant,
            executable=not any(
                step.action == "blocked" for step in self.workflow_steps
            ),
        )

    def render(self, request: object, *, on_progress=None) -> ConversionResultView:
        self.calls.append(("render", request))
        if self.render_error is not None:
            raise self.render_error
        paths, selected = request  # type: ignore[misc]
        assert selected.output is not None
        executed_stages = (
            tuple(step.stage for step in self.workflow_steps if step.action != "reuse")
            if self.workflow_steps
            else ("render", "compose", "export")
        )
        reused_stages = (
            tuple(step.stage for step in self.workflow_steps if step.action == "reuse")
            if self.workflow_steps
            else ("convert", "compile")
        )
        return ConversionResultView(
            output=selected.output,
            workspace=paths.bundle,
            workspace_mode="bundle",
            executed_stages=executed_stages,
            reused_stages=reused_stages,
            variant=self.result_variant,
        )

    def list_engines(self) -> tuple[readio_api.EngineInfo, ...]:
        self.calls.append(("engines",))
        return (
            readio_api.EngineInfo(
                id="engine-a",
                version=None,
                installed=True,
                runnable=True,
                features=(),
            ),
        )

    def list_targets(self, **kwargs: object) -> tuple[readio_api.TargetInfo, ...]:
        self.calls.append(("targets", kwargs))
        return (
            readio_api.TargetInfo(
                id="target-a",
                languages=("en-US",),
                status="ready",
                runtime_available=True,
                default_voice="voice-a",
                voice_count=2,
                qualities=(),
                voice_mode="named",
                sample_rate=24000,
                features=("named_voices", "lexicons"),
                reference_only=False,
            ),
        )

    def list_voices(self, **kwargs: object) -> tuple[readio_api.VoiceInfo, ...]:
        self.calls.append(("voices", kwargs))
        return (
            readio_api.VoiceInfo(
                "voice-a", "en-US", "en-US", "English", "unknown", "builtin", True, True
            ),
            readio_api.VoiceInfo(
                "voice-b",
                "en-US",
                "en-US",
                "English",
                "unknown",
                "builtin",
                False,
                True,
            ),
        )

    def list_lexicons(self, **kwargs: object) -> object:
        self.calls.append(("lexicons", kwargs))
        return {
            **kwargs,
            "catalog_available": True,
            "diagnostics": [],
            "entries": [{"selector": "lexhint", "installed": True}],
        }

    def inspect_lexicon(self, selector: str, **kwargs: object) -> object:
        self.calls.append(("lexicon_inspect", selector, kwargs))
        return {"selector": selector, **kwargs, "installed": True}

    def inspect_lexicon_file(self, path: Path, *, engine: str) -> object:
        self.calls.append(("g2lex_inspect", path, engine))
        return {"path": path, "engine": engine, "valid": True}

    def inspect_pronunciation_stack(
        self, binding: dict[str, object], *, language: str
    ) -> object:
        self.calls.append(("pronunciation_stack", binding, language))
        return {
            "engine": binding["renderer"],
            "language": language,
            "target": binding["target_id"],
            "sources": [],
            "precedence": ["local G2Lex", "lexhint", "engine defaults"],
            "fallback": [],
            "unresolved": False,
            "diagnostics": [],
        }

    def list_spacy_models(self, language: str) -> tuple[SpacyModelView, ...]:
        self.calls.append(("spacy_list", language))
        return tuple(
            SpacyModelView(
                language=language,
                tier=tier,
                model=f"{language}_core_web_{tier}",
                installed=tier in {"sm", "lg"},
                spacy_version="3.8.16",
                model_version="3.8.0" if tier in {"sm", "lg"} else None,
            )
            for tier in ("sm", "md", "lg", "trf")
        )

    def inspect_spacy_model(self, language: str, tier: str) -> SpacyModelView:
        self.calls.append(("spacy_inspect", language, tier))
        return SpacyModelView(
            language=language,
            tier=tier,
            model=f"en_core_web_{tier}",
            installed=self.spacy_installed,
            spacy_version="3.8.16",
            model_version="3.8.0" if self.spacy_installed else None,
        )

    def ensure_spacy_model(
        self, language: str, tier: str, *, offline: bool = False
    ) -> SpacyModelView:
        self.calls.append(("spacy_ensure", language, tier, offline))
        if offline and not self.spacy_installed:
            raise InputValidationError("spaCy model is missing in offline mode.")
        self.spacy_installed = True
        return SpacyModelView(
            language=language,
            tier=tier,
            model=f"en_core_web_{tier}",
            installed=True,
            spacy_version="3.8.16",
            model_version="3.8.0",
        )


class _ProgressSpy:
    instances: ClassVar[list[_ProgressSpy]] = []

    def __init__(
        self,
        *,
        chapters: tuple[BookChapterView, ...] = (),
        selected_chapters: str | None = None,
        workflow: WorkflowPlanView | None = None,
    ) -> None:
        self.chapters = chapters
        self.selected_chapters = selected_chapters
        self.workflow = workflow
        self.elapsed_seconds = 125.0
        self.close_calls: list[bool] = []
        self.__class__.instances.append(self)

    def __call__(self, event: object) -> None:
        del event

    def close(self, *, success: bool = False) -> None:
        self.close_calls.append(success)


def _invoke(
    monkeypatch,
    backend: _Backend,
    args: list[str],
    *,
    mode: InteractionMode | None = None,
):
    service = AudiobookApplicationService(backend)
    mode = mode or InteractionMode(
        interactive=False,
        json=True,
        live_progress=False,
        confirm=False,
    )
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))
    monkeypatch.setattr(cli_app, "resolve_interaction_mode", lambda **kwargs: mode)
    return CliRunner().invoke(app, args, color=False, env={"FORCE_COLOR": ""})


def test_pronunciation_cli_discovers_inspects_and_reports_stack(
    monkeypatch, tmp_path: Path
) -> None:
    backend = _Backend()
    service = AudiobookApplicationService(backend)
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))

    listed = CliRunner().invoke(
        app,
        [
            "pronunciation",
            "list",
            "--engine",
            "engine-a",
            "--language",
            "en-US",
            "--target",
            "target-a",
            "--offline",
            "--preference",
            "installed-only",
            "--json",
        ],
        color=False,
    )
    assert listed.exit_code == 0, listed.output
    catalog = json.loads(listed.output)
    assert catalog["entries"][0]["selector"] == "lexhint"
    assert backend.calls[-1] == (
        "lexicons",
        {
            "engine": "engine-a",
            "language": "en-US",
            "target": "target-a",
            "offline": True,
            "refresh": False,
            "preference": "installed-only",
        },
    )

    source = tmp_path / "book.epub"
    source.touch()
    project = tmp_path / "book.ttsforge"
    project.mkdir()
    paths = ProjectPaths.for_root(project)
    paths.intent.touch()
    paths.profile.touch()
    local = tmp_path / "dictionary.g2lex"
    inspected = CliRunner().invoke(
        app,
        [
            "pronunciation",
            "inspect",
            "lexhint",
            "--engine",
            "engine-a",
            "--language",
            "en-US",
            "--target",
            "target-a",
            "--json",
        ],
        color=False,
    )
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.output)["selector"] == "lexhint"

    local.touch()
    file_inspection = CliRunner().invoke(
        app,
        ["pronunciation", "inspect-file", str(local), "--engine", "engine-a", "--json"],
        color=False,
    )
    assert file_inspection.exit_code == 0, file_inspection.output
    assert json.loads(file_inspection.output)["valid"] is True
    backend.saved[project] = AudiobookRequest(
        source=source,
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        engine_options={"speed": 1.1},
        pronunciation=PronunciationSelection(
            lexicons=("lexhint", "second"),
            g2lex_files=(local,),
            lexicon_data_policy="installed-only",
        ),
    )
    stack = CliRunner().invoke(
        app, ["pronunciation", "stack", str(project), "--json"], color=False
    )
    assert stack.exit_code == 0, stack.output
    payload = json.loads(stack.output)
    assert payload["precedence"] == ["local G2Lex", "lexhint", "engine defaults"]
    binding = next(
        call[1] for call in backend.calls if call[0] == "pronunciation_stack"
    )
    assert binding["options"]["lexicons"] == ("lexhint", "second")
    assert binding["options"]["g2lex_files"] == (local,)
    assert binding["options"]["lexicon_data_policy"] == "installed-only"


def test_convert_preserves_pronunciation_order_and_explicit_empty(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    local = tmp_path / "dictionary.g2lex"
    backend = _Backend()
    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "off",
            "--lexicon",
            "first",
            "--lexicon",
            "second",
            "--g2lex",
            str(local),
            "--lexicon-data-policy",
            "installed-only",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    selected = json.loads(result.output)["request"]["pronunciation"]
    assert selected["lexicons"] == ["first", "second"]
    assert selected["g2lex_files"] == [str(local)]
    assert selected["lexicon_data_policy"] == "installed-only"

    cleared = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "off",
            "--clear-pronunciation",
            "--json",
        ],
    )
    assert cleared.exit_code == 0, cleared.output
    selected = json.loads(cleared.output)["request"]["pronunciation"]
    assert selected["lexicons"] == []
    assert selected["g2lex_files"] == []


def test_narration_create_accepts_ordered_pronunciation_options(
    monkeypatch, tmp_path: Path
) -> None:
    class _Narrations:
        def __init__(self) -> None:
            self.paths: ProjectPaths | None = None
            self.options: dict[str, object] = {}

        def create(self, paths: ProjectPaths, **kwargs: object):
            self.paths = paths
            self.options = kwargs
            return type(
                "CreatedNarration",
                (),
                {"id": "narration-a", "display_name": "Test", "output": None},
            )()

    project = tmp_path / "project.ttsforge"
    project.mkdir()
    local = tmp_path / "dictionary.g2lex"
    service = _Narrations()
    monkeypatch.setattr(cli_app, "_narration_service", lambda: (None, service))
    result = CliRunner().invoke(
        app,
        [
            "narration",
            "create",
            str(project),
            "--name",
            "Test",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--lexicon",
            "first",
            "--lexicon",
            "second",
            "--g2lex",
            str(local),
            "--lexicon-data-policy",
            "installed-only",
        ],
        color=False,
    )
    assert result.exit_code == 0, result.output
    selection = service.options["pronunciation"]
    assert selection.lexicons == ("first", "second")
    assert selection.g2lex_files == (local,)
    assert selection.lexicon_data_policy == "installed-only"


def _setup_prompt(text: str, **kwargs: object) -> str:
    if text.startswith("Chapters to include"):
        return str(kwargs["default"])
    if text == "spaCy model":
        return str(kwargs["default"])
    if text == "Speech replacement profile":
        return str(kwargs["default"])
    if text == "Speech replacement profile path":
        return ""
    if text.startswith("Pause timing"):
        return str(kwargs["default"])
    if text == "Choice":
        return str(kwargs["default"])
    if text.startswith("Narration to resume"):
        return str(kwargs["default"])
    if text.startswith("Baseline narration"):
        return str(kwargs["default"]) or "1"
    return "1"


def _retention_only_prompt(text: str, **kwargs: object) -> str:
    if text == "Audio retention":
        return str(kwargs["default"])
    if text == "Choice":
        return str(kwargs["default"])
    if text.startswith("Narration to resume"):
        return str(kwargs["default"])
    pytest.fail("unexpected setup prompt")


def _language_prompt(text: str, **kwargs: object) -> str:
    return "de" if text == "Language" else _setup_prompt(text, **kwargs)


def _interactive_convert_args(source: Path) -> list[str]:
    return [
        "convert",
        str(source),
        "--language",
        "en-US",
        "--engine",
        "engine-a",
        "--target",
        "target-a",
        "--voice",
        "voice-a",
        "--spacy",
        "off",
        "--pause-timing",
        "engaging",
    ]


def _interactive_mode() -> InteractionMode:
    return InteractionMode(
        interactive=True,
        json=False,
        live_progress=False,
        confirm=False,
    )


def test_convert_persists_setup_before_preflight_and_uses_m4b(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "off",
            "--speech-profile",
            str(tmp_path / "speech.toml"),
            "--pause-timing",
            "natural",
            "--replace-output",
            "--rebuild-from",
            "render",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["result"]["output"] == str(tmp_path / "book.m4b")
    assert payload["request"]["replace_output"] is True
    assert payload["request"]["rebuild_from"] == "render"
    assert payload["request"]["spacy"] == "off"
    assert payload["request"]["speech_profile"] == str(tmp_path / "speech.toml")
    assert payload["request"]["pause_timing"] == "natural"
    assert payload["spacy_model"] is None
    assert [call[0] for call in backend.calls[-4:]] == [
        "save",
        "request",
        "inspect",
        "render",
    ]


def test_interactive_convert_confirms_and_renders_runnable_compose_recovery(
    monkeypatch, tmp_path: Path
) -> None:
    _ProgressSpy.instances.clear()
    events: list[str] = []
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )

    def create_progress(*args: object, **kwargs: object) -> _ProgressSpy:
        del args
        events.append("progress")
        return _ProgressSpy(**kwargs)

    def confirm(prompt: str, **kwargs: object) -> bool:
        del kwargs
        assert prompt == "Create this audiobook?"
        events.append("confirm")
        return True

    monkeypatch.setattr(cli_app, "LiveReadioProgress", create_progress)
    monkeypatch.setattr(cli_app, "LineReadioProgress", create_progress)
    monkeypatch.setattr(cli_app.typer, "prompt", _setup_prompt)
    monkeypatch.setattr(cli_app.typer, "confirm", confirm)
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.workflow_steps = (
        WorkflowStepView(
            stage="render",
            package="voicerender",
            action="replace",
            selector=None,
            reason="Readio requested a safe rerender.",
            state="complete",
        ),
        WorkflowStepView(
            stage="compose",
            package="audiocompose",
            action="replace",
            selector=None,
            reason="Rebuild this stale stage safely.",
            state="stale",
        ),
        WorkflowStepView(
            stage="export",
            package="audioexport",
            action="execute",
            selector=None,
            reason="Not started.",
            state="not_started",
        ),
    )
    original_render = backend.render

    def render(request: object, *, on_progress=None) -> ConversionResultView:
        events.append("render")
        return original_render(request, on_progress=on_progress)

    monkeypatch.setattr(backend, "render", render)
    mode = replace(_interactive_mode(), live_progress=True, confirm=True)

    result = _invoke(monkeypatch, backend, _interactive_convert_args(source), mode=mode)

    assert result.exit_code == 0, result.output
    assert events == ["confirm", "progress", "render"]
    assert len(_ProgressSpy.instances) == 1
    assert "compose" in output.getvalue()
    assert "replace" in output.getvalue()
    assert "stale" in output.getvalue()

    assert "render" in output.getvalue()
    assert "complete" in output.getvalue()
    assert "export" in output.getvalue()
    assert "execute" in output.getvalue()


def test_interactive_blocked_preflight_displays_all_stages_without_prompt_or_render(
    monkeypatch, tmp_path: Path
) -> None:
    _ProgressSpy.instances.clear()
    events: list[str] = []
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )

    def unexpected_progress(*args: object, **kwargs: object) -> _ProgressSpy:
        del args, kwargs
        events.append("progress")
        return _ProgressSpy()

    def confirm(prompt: str, **kwargs: object) -> bool:
        del prompt, kwargs
        events.append("confirm")
        return True

    monkeypatch.setattr(cli_app, "LiveReadioProgress", unexpected_progress)
    monkeypatch.setattr(cli_app, "LineReadioProgress", unexpected_progress)
    monkeypatch.setattr(cli_app.typer, "prompt", _setup_prompt)
    monkeypatch.setattr(cli_app.typer, "confirm", confirm)
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.workflow_steps = (
        WorkflowStepView(
            stage="compose",
            package="audiocompose",
            action="blocked",
            selector="failed-work",
            reason="Selected composition work failed.",
            state="error",
        ),
        WorkflowStepView(
            stage="export",
            package="audioexport",
            action="blocked",
            selector=None,
            reason="Composition output is unavailable.",
            state="error",
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=replace(_interactive_mode(), live_progress=True, confirm=True),
    )

    assert result.exit_code == 1
    assert "compose" in output.getvalue()
    assert "export" in output.getvalue()
    assert "blocked" in output.getvalue()
    assert "Selected composition work failed." in result.output
    assert "Composition output is unavailable." in result.output
    assert "workflow_blocked" in result.output
    assert events == []
    assert _ProgressSpy.instances == []
    assert not any(call[0] == "render" for call in backend.calls)


@pytest.mark.parametrize(
    ("mode", "option"),
    [
        (InteractionMode(False, True, False, False), "--json"),
        (InteractionMode(False, False, False, False), "--non-interactive"),
    ],
)
def test_noninteractive_blocked_preflight_reports_structured_error_without_render(
    monkeypatch, tmp_path: Path, mode: InteractionMode, option: str
) -> None:
    _ProgressSpy.instances.clear()
    events: list[str] = []

    def unexpected_interaction(*args: object, **kwargs: object) -> bool:
        del args, kwargs
        events.append("interaction")
        return True

    def unexpected_progress(*args: object, **kwargs: object) -> _ProgressSpy:
        del args, kwargs
        events.append("progress")
        return _ProgressSpy()

    monkeypatch.setattr(cli_app.typer, "confirm", unexpected_interaction)
    monkeypatch.setattr(cli_app, "LiveReadioProgress", unexpected_progress)
    monkeypatch.setattr(cli_app, "LineReadioProgress", unexpected_progress)
    monkeypatch.setattr(cli_app, "NullReadioProgress", unexpected_progress)
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.workflow_steps = (
        WorkflowStepView(
            stage="compose",
            package="audiocompose",
            action="blocked",
            selector="failed-work",
            reason="Readio marked composition blocked.",
            state="error",
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), option],
        mode=mode,
    )

    assert result.exit_code == 1
    assert "workflow_blocked" in result.output
    details = next(
        json.loads(line) for line in result.output.splitlines() if line.startswith("{")
    )
    assert details["blocked_steps"][0]["stage"] == "compose"
    assert details["blocked_steps"][0]["reason"] == "Readio marked composition blocked."
    assert events == []
    assert _ProgressSpy.instances == []
    assert not any(call[0] == "render" for call in backend.calls)


def test_concrete_spacy_model_is_provisioned_before_preflight(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.spacy_installed = False

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "trf",
            "--yes",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["spacy_model"]["model"] == "en_core_web_trf"
    assert payload["spacy_model"]["model_version"] == "3.8.0"
    names = [call[0] for call in backend.calls]
    assert names.index("save") < names.index("spacy_inspect")
    assert names.index("spacy_inspect") < names.index("spacy_ensure")
    assert names.index("spacy_ensure") < names.index("inspect")


def test_offline_missing_spacy_model_fails_before_preflight(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.spacy_installed = False

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "trf",
            "--offline",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "spaCy model is missing in offline mode" in result.output
    names = [call[0] for call in backend.calls]
    assert "save" in names
    assert "spacy_ensure" in names
    assert "inspect" not in names
    assert "render" not in names


def test_auto_spacy_does_not_inspect_or_provision_a_model(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "auto",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["request"]["spacy"] == "auto"
    assert payload["spacy_model"] is None
    assert not any(call[0].startswith("spacy_") for call in backend.calls)


def test_setup_summary_shows_persisted_settings_and_resolved_spacy(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    console_output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=console_output, width=160, highlight=False, markup=False),
    )
    mode = InteractionMode(
        interactive=False,
        json=False,
        live_progress=False,
        confirm=False,
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--spacy",
            "sm",
            "--speech-profile",
            str(tmp_path / "speech.toml"),
            "--pause-timing",
            "engaging",
            "--yes",
        ],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    output = console_output.getvalue()
    assert "en_core_web_sm 3.8.0" in output
    assert str(tmp_path / "speech.toml") in output
    assert "engaging" in output


def test_retry_reuses_saved_settings_without_repeating_setup_questions(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    speech_profile = tmp_path / "speech.toml"
    backend = _Backend()
    backend.render_error = WorkflowFailureError(
        "temporary renderer failure", category="render-stage failure"
    )
    mode = InteractionMode(
        interactive=True,
        json=False,
        live_progress=False,
        confirm=False,
    )
    monkeypatch.setattr(cli_app.typer, "prompt", _setup_prompt)
    first = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--voice",
            "voice-a",
            "--spacy",
            "md",
            "--speech-profile",
            str(speech_profile),
            "--pause-timing",
            "natural",
            "--yes",
        ],
        mode=mode,
    )

    assert first.exit_code == 1
    assert backend.saved
    saved = next(iter(backend.saved.values()))
    assert saved.spacy == "md"
    assert saved.speech_profile == speech_profile
    assert saved.pause_timing == "natural"
    backend.render_error = None
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        _retention_only_prompt,
    )

    retry = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--yes"],
        mode=mode,
    )

    assert retry.exit_code == 0, retry.output
    assert backend.render_request is not None
    request = backend.render_request[1]
    assert request.spacy == "md"
    assert request.speech_profile == speech_profile
    assert request.pause_timing == "natural"
    assert sum(call[0] == "load" for call in backend.calls) >= 1


def test_output_replacement_and_stage_rebuild_are_separate_controls(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--replace-output",
            "--rebuild-from",
            "render",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert backend.render_request is not None
    request = backend.render_request[1]
    assert request.replace_output is True
    assert request.rebuild_from == "render"


def test_discovery_commands_return_normalized_json(monkeypatch) -> None:
    backend = _Backend()

    targets_result = _invoke(
        monkeypatch,
        backend,
        ["targets", "--engine", "engine-a", "--language", "en-US", "--json"],
    )
    voices_result = _invoke(
        monkeypatch,
        backend,
        ["voices", "--engine", "engine-a", "--target", "target-a", "--json"],
    )

    assert targets_result.exit_code == 0, targets_result.output
    assert json.loads(targets_result.output)[0]["id"] == "target-a"
    assert voices_result.exit_code == 0, voices_result.output
    assert json.loads(voices_result.output)[0]["id"] == "voice-a"


def test_list_and_info_use_source_inspection_without_creating_a_project(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    listed = _invoke(monkeypatch, backend, ["list", str(source), "--json"])
    info = _invoke(monkeypatch, backend, ["info", str(source), "--json"])

    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["chapters"][0]["title"] == "Opening"
    assert info.exit_code == 0, info.output
    payload = json.loads(info.output)
    assert payload["title"] == "Book title"
    assert payload["project"] == str(tmp_path / "book.ttsforge")
    assert payload["saved_setup"] is None
    assert not (tmp_path / "book.ttsforge").exists()


def test_legacy_project_is_rejected_without_mutation(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    legacy = tmp_path / "old.ssmdbook"
    legacy.mkdir()
    marker = legacy / "project.toml"
    marker.write_text("old state", encoding="utf-8")
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--project",
            str(legacy),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "TTSForge/Readio 0.4 project" in result.output
    assert marker.read_text(encoding="utf-8") == "old state"
    assert backend.calls == []


def test_engines_lists_public_discovery_results_as_json(monkeypatch) -> None:
    backend = _Backend()

    result = _invoke(monkeypatch, backend, ["engines", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)[0]["id"] == "engine-a"


def test_status_uses_saved_setup_and_readonly_workflow_inspection(
    monkeypatch, tmp_path: Path
) -> None:
    backend = _Backend()
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    paths.root.mkdir()
    paths.intent.touch()
    paths.profile.touch()
    backend.saved[paths.root] = AudiobookRequest(
        source=tmp_path / "book.epub",
        language="en-US",
        engine="engine-a",
        target="target-a",
        output=tmp_path / "book.m4b",
    )

    result = _invoke(
        monkeypatch,
        backend,
        ["status", "--project", str(paths.root), "--json"],
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["source"] == str(tmp_path / "book.epub")
    assert [call[0] for call in backend.calls] == [
        "load",
        "request",
        "inspect",
    ]


def test_unknown_rebuild_stage_is_rejected_before_setup(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--rebuild-from", "unknown", "--json"],
    )

    assert result.exit_code == 2
    assert "Choose --rebuild-from" in unstyle(result.output)
    assert backend.calls == []


def test_cli_displays_structured_readio_stage_errors(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    diagnostics = tmp_path / "render-diagnostics.json"
    project = tmp_path / "book.ttsforge"
    backend.render_error = WorkflowStageError(
        "render",
        "Engine returned invalid rendered speech: "
        "audio exceeds PCM full-scale range [-1, 1] (peak=1.074020)",
        package="voicerender",
        selector="speech 29",
        code="stage_failed",
        cause=RuntimeError("invalid sample"),
        details={
            "specialist_code": "synthesis.backend_error",
            "specialist_error_type": "EngineBackendError",
            "specialist_error_message": (
                "The synthesis backend rejected rendered audio."
            ),
            "error_engine": "kokoro",
            "error_segment_number": 29,
            "error_segment_id": "speech-29",
            "chapter_source_number": 10,
            "chapter_id": "chapter-10",
            "render_diagnostics": str(diagnostics),
            "error_root_cause_type": "ValueError",
            "error_root_cause_message": "PCM peak exceeds 1.0.",
            "saved_setup": {
                "project": str(project),
                "intent": str(project / "render.readio.toml"),
                "profile": str(project / "narrator.renderprofile.toml"),
            },
            "attempt": 2,
        },
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "Error (render-stage failure)" in result.output
    assert "Engine returned invalid rendered speech:" in result.output
    assert "Stage: render" in result.output
    assert "Package: voicerender" in result.output
    assert "Selector: speech 29" in result.output
    assert "Code: stage_failed" in result.output
    assert "Specialist code: synthesis.backend_error" in result.output
    assert "Error type: EngineBackendError" in result.output
    assert (
        "Specialist message: The synthesis backend rejected rendered audio."
        in result.output
    )
    assert "Engine: kokoro" in result.output
    assert "Speech: 29" in result.output
    assert "Speech ID: speech-29" in result.output
    assert "Chapter: 10" in result.output
    assert "Chapter ID: chapter-10" in result.output
    assert f"Diagnostics: {diagnostics}" in result.output
    assert "Root cause type: ValueError" in result.output
    assert "Root cause: PCM peak exceeds 1.0." in result.output
    assert f"Saved setup remains available in {project}." in result.output
    assert f"Intent: {project / 'render.readio.toml'}" in result.output
    assert f"Profile: {project / 'narrator.renderprofile.toml'}" in result.output
    assert (
        "Resolve the renderer issue, then rerun the same convert command."
        in result.output
    )
    assert 'Details: {"attempt": 2}' in result.output
    assert "specialist_code" not in result.output
    assert "saved_setup" not in result.output
    assert "render_diagnostics" not in result.output
    assert "reused" not in result.output
    assert "Error (workflow preflight failure)" not in result.output


def test_interactive_setup_confirms_derived_language_and_filters_discovery(
    monkeypatch, tmp_path: Path
) -> None:
    backend = _Backend()
    preparation = AudiobookApplicationService(backend).prepare_setup(
        AudiobookRequest(source=tmp_path / "book.epub"), InputOverrides()
    )
    preparation = replace(
        preparation,
        request=replace(
            preparation.request,
            engine="saved-engine",
            target="saved-target",
            voice="saved-voice",
            engine_options={"quality": "old"},
            speed=1.2,
        ),
        origins=SetupOrigins(
            project=frozenset({"engine", "target", "voice", "engine_options", "speed"}),
            derived=frozenset({"language", "chapters"}),
        ),
    )
    prompts: list[tuple[str, object]] = []
    events: list[tuple[str, str]] = []

    def list_models(language: str) -> tuple[SpacyModelView, ...]:
        events.append(("inventory", language))
        return ()

    backend.list_spacy_models = list_models

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append((text, kwargs))
        if text == "Language":
            events.append(("confirmed", "de"))
            return "de"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    selected = cli_app._complete_interactive_setup(backend, preparation)

    assert selected.language == "de"
    assert selected.engine == "engine-a"
    assert selected.target == "target-a"
    assert selected.voice == "voice-a"
    assert selected.engine_options == {}
    assert selected.speed is None
    assert selected.spacy == "sm"
    assert selected.speech_profile is None
    assert selected.pause_timing == "engaging"
    assert prompts[2] == ("spaCy model", {"default": "sm"})
    assert prompts[-1] == (
        "Pause timing (fixed/natural/engaging)",
        {"default": "engaging"},
    )
    assert prompts[0][0].startswith("Chapters to include")
    assert prompts[1] == ("Language", {"default": "en-US"})
    target_call = next(call[1] for call in backend.calls if call[0] == "targets")
    assert target_call["language"] == "de"
    voice_call = next(call[1] for call in backend.calls if call[0] == "voices")
    assert voice_call["language"] == "de"
    assert events == [("confirmed", "de"), ("inventory", "de")]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("5", "lg"), ("trf", "trf"), ("off", "off"), ("auto", "auto")],
)
def test_spacy_tier_menu_marks_installed_concrete_tiers_and_keeps_selection(
    monkeypatch, answer: str, expected: str
) -> None:
    models = tuple(
        SpacyModelView(
            language="en",
            tier=tier,
            model=f"en_core_web_{tier}",
            installed=tier in {"sm", "lg"},
            spacy_version="3.8.16",
            model_version="3.8.0" if tier in {"sm", "lg"} else None,
        )
        for tier in ("sm", "md", "lg", "trf")
    )
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    monkeypatch.setattr(cli_app.typer, "prompt", lambda *args, **kwargs: answer)

    assert cli_app._choose_spacy_tier("sm", models) == expected

    lines = output.getvalue().splitlines()
    assert any(
        line.startswith("  3.") and "sm" in line and "[installed]" in line
        for line in lines
    )
    assert any(
        line.startswith("  4.") and "md" in line and "[installed]" not in line
        for line in lines
    )
    assert any(
        line.startswith("  5.") and "lg" in line and "[installed]" in line
        for line in lines
    )
    assert any(
        line.startswith("  6.") and "trf" in line and "[installed]" not in line
        for line in lines
    )
    assert all(
        "[installed]" not in line for line in lines if "off" in line or "auto" in line
    )


def test_empty_optional_catalog_is_rendered_before_prompt(monkeypatch) -> None:
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )

    def prompt(text: str, **kwargs: object) -> str:
        rendered = output.getvalue()
        assert "Voices for en-US / target-a (0)" in rendered
        assert "No matching items." in rendered
        return ""

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    assert (
        cli_app._choose_catalog_value("Voices for en-US / target-a", (), optional=True)
        is None
    )


@pytest.mark.parametrize("origin", ["explicit", "project"])
def test_explicit_and_saved_language_suppress_interactive_prompt(
    monkeypatch, tmp_path: Path, origin: str
) -> None:
    backend = _Backend()
    source = tmp_path / "book.epub"
    request = AudiobookRequest(
        source=source,
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
    )
    origins = SetupOrigins(
        explicit=frozenset({"language"}) if origin == "explicit" else frozenset(),
        project=(
            frozenset({"language", "engine", "target", "voice", "chapters"})
            if origin == "project"
            else frozenset({"engine", "target", "voice"})
        ),
    )
    preparation = SetupPreparation(
        paths=ProjectPaths.for_source(source),
        inspection=backend.inspect_source(source),
        request=request,
        origins=origins,
        reused=origin == "project",
    )

    def unexpected_prompt(text: str, **kwargs: object) -> str:
        if text == "Language":
            pytest.fail("explicit and saved language must not prompt")
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", unexpected_prompt)

    selected = cli_app._complete_interactive_setup(backend, preparation)

    assert selected.language == "en-US"


def test_explicit_voice_is_rejected_when_language_filter_invalidates_it(
    monkeypatch, tmp_path: Path
) -> None:
    backend = _Backend()
    backend.list_voices = lambda **kwargs: ()
    source = tmp_path / "book.epub"
    request = AudiobookRequest(
        source=source,
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
    )
    preparation = SetupPreparation(
        paths=ProjectPaths.for_source(source),
        inspection=backend.inspect_source(source),
        request=request,
        origins=SetupOrigins(
            project=frozenset({"chapters"}),
            explicit=frozenset({"engine", "target", "voice"}),
            derived=frozenset({"language"}),
        ),
        reused=False,
    )
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        _language_prompt,
    )

    with pytest.raises(InputValidationError, match="Voice 'voice-a' is not available"):
        cli_app._complete_interactive_setup(backend, preparation)


def test_catalog_lists_curated_human_metadata_and_default_voice(monkeypatch) -> None:
    backend = _Backend()
    backend.list_targets = lambda **kwargs: (
        readio_api.TargetInfo(
            id="target-a",
            languages=("en", "de"),
            status="ready",
            runtime_available=True,
            default_voice="af_heart",
            voice_count=2,
            qualities=("fp32",),
            voice_mode="static",
            sample_rate=24000,
            features=("named_voices", "lexicons"),
            reference_only=False,
        ),
    )
    backend.list_voices = lambda **kwargs: (
        readio_api.VoiceInfo(
            id="af_heart",
            language="en",
            locale="en-US",
            language_label="American English",
            gender="female",
            kind="builtin",
            default=True,
            runtime_available=True,
        ),
    )
    targets = _invoke(
        monkeypatch,
        backend,
        ["targets", "--engine", "kokoro", "--language", "en"],
    )
    voices = _invoke(
        monkeypatch,
        backend,
        ["voices", "--engine", "kokoro", "--target", "target-a", "--language", "en"],
    )

    assert targets.exit_code == 0, targets.output
    assert "en/de" in targets.output
    assert "2 voices" in targets.output
    assert "fp32" in targets.output and "24 kHz" in targets.output
    assert "private_target_payload" not in targets.output
    assert voices.exit_code == 0, voices.output
    assert "af_heart" in voices.output and "[default]" in voices.output
    assert "female" in voices.output and "en-US" in voices.output
    assert "American English" in voices.output
    assert "private_voice_payload" not in voices.output


@pytest.mark.parametrize(
    ("answer", "expected_voice"),
    [("1", "AV_ariala"), ("AV_brody", "AV_brody"), ("", None)],
)
def test_interactive_voice_picker_uses_named_results_and_persists_selection(
    monkeypatch, tmp_path: Path, answer: str, expected_voice: str | None
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.list_targets = lambda **kwargs: (
        readio_api.TargetInfo(
            id="akinvox-multispeaker-v1",
            languages=("en", "de"),
            status="ready",
            runtime_available=True,
            default_voice="AV_ariala",
            voice_count=16,
            qualities=("fp32",),
            voice_mode="static",
            sample_rate=24000,
            features=("named_voices", "lexicons"),
            reference_only=False,
        ),
    )
    returned_voices = (
        readio_api.VoiceInfo(
            "AV_ariala", "en", "en-US", "English", "female", "builtin", True, True
        ),
        readio_api.VoiceInfo(
            "AV_brody", "en", "en-US", "English", "male", "builtin", False, True
        ),
    )
    voice_calls: list[dict[str, object]] = []

    def list_voices(**kwargs: object) -> tuple[object, ...]:
        voice_calls.append(kwargs)
        return returned_voices

    backend.list_voices = list_voices
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda text, **kwargs: (
            answer if text.startswith("Voices for") else str(kwargs.get("default", "1"))
        ),
    )
    mode = InteractionMode(
        interactive=True,
        json=False,
        live_progress=False,
        confirm=False,
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "kokoro",
            "--spacy",
            "off",
        ],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    rendered = output.getvalue()
    assert "Kokoro targets for en-US (1)" in rendered
    assert "16 voices" in rendered
    assert "Voices for en-US / akinvox-multispeaker-v1 (2)" in rendered
    assert "AV_ariala" in rendered and "[default]" in rendered
    assert "AV_brody" in rendered
    assert "kokoro:akinvox-multispeaker-v1" not in rendered
    voice_call = {
        "engine": "kokoro",
        "target": "akinvox-multispeaker-v1",
        "language": "en-US",
        "offline": False,
        "refresh": False,
    }
    assert voice_calls == [voice_call] * (2 if expected_voice is not None else 1)
    saved = next(iter(backend.saved.values()))
    assert saved.voice == expected_voice
    assert backend.render_request is not None
    assert backend.render_request[1].voice == expected_voice


def test_reference_only_target_is_hidden_interactively_and_rejected_noninteractive(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    reference_target = readio_api.TargetInfo(
        id="reference-only",
        languages=("en",),
        status="ready",
        runtime_available=False,
        default_voice=None,
        voice_count=0,
        qualities=(),
        voice_mode=None,
        sample_rate=None,
        features=("reference_voice",),
        reference_only=True,
    )
    normal_target = readio_api.TargetInfo(
        id="target-a",
        languages=("en",),
        status="ready",
        runtime_available=True,
        default_voice="voice-a",
        voice_count=1,
        qualities=(),
        voice_mode="named",
        sample_rate=24000,
        features=("named_voices",),
        reference_only=False,
    )
    backend = _Backend()
    backend.list_targets = lambda **kwargs: (reference_target, normal_target)
    source = tmp_path / "book.epub"
    request = AudiobookRequest(
        source=source,
        language="en",
        engine="engine-a",
        voice="voice-a",
    )
    preparation = SetupPreparation(
        paths=ProjectPaths.for_source(source),
        inspection=backend.inspect_source(source),
        request=request,
        origins=SetupOrigins(
            project=frozenset({"language", "engine", "voice", "chapters"})
        ),
        reused=True,
    )
    monkeypatch.setattr(cli_app.typer, "prompt", _setup_prompt)

    selected = cli_app._complete_interactive_setup(backend, preparation)
    output = capsys.readouterr().out

    assert selected.target == "target-a"
    assert "target-a" in output
    assert "reference-only" not in output

    source.touch()
    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en",
            "--engine",
            "engine-a",
            "--target",
            "reference-only",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "requires reference audio" in result.output
    assert not any(call[0] == "save" for call in backend.calls)


def test_catalog_selection_accepts_numeric_and_identifier_values(monkeypatch) -> None:
    choices = (
        cli_app.engine_choice_view(
            readio_api.EngineInfo("kokoro", None, True, True, ())
        ),
        cli_app.engine_choice_view(
            readio_api.EngineInfo("piper", None, True, True, ())
        ),
    )
    answers = iter(("2", "kokoro"))
    monkeypatch.setattr(cli_app.typer, "prompt", lambda *args, **kwargs: next(answers))

    assert cli_app._choose_catalog_value("Engines", choices) == "piper"
    assert cli_app._choose_catalog_value("Engines", choices) == "kokoro"


@pytest.mark.parametrize(("selection", "expected"), [("all", "all"), ("2-3,4", "2-4")])
def test_fresh_interactive_conversion_displays_and_persists_chapter_selection(
    monkeypatch, tmp_path: Path, selection: str, expected: str
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    chapter_prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        if text.startswith("Chapters to include"):
            chapter_prompts.append(text)
            rendered = output.getvalue()
            assert "4 chapters detected" in rendered
            assert all(
                title in rendered
                for title in ("Opening", "Arrival", "Conflict", "Ending")
            )
            return selection
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert len(chapter_prompts) == 1
    saved = backend.saved[ProjectPaths.for_source(source).root]
    assert saved.chapters == expected
    assert "Chapters" in output.getvalue()
    assert expected in output.getvalue()


def test_interactive_invalid_chapter_selection_reprompts(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    answers = iter(("9", "2-3"))
    prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        if text.startswith("Chapters to include"):
            prompts.append(text)
            return next(answers)
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert len(prompts) == 2
    assert "Chapter 9 exceeds total chapters (4)" in result.output
    assert backend.saved[ProjectPaths.for_source(source).root].chapters == "2-3"


def test_explicit_chapters_suppress_interactive_chapter_prompt(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    def prompt(text: str, **kwargs: object) -> str:
        if text.startswith("Chapters to include"):
            pytest.fail("explicit chapters must suppress the chapter prompt")
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--chapters", "3,1,2"],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert backend.saved[ProjectPaths.for_source(source).root].chapters == "1-3"
    assert "4 chapters detected" not in result.output


def test_saved_none_suppresses_discovery_and_chapter_prompts(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    project = tmp_path / "saved.ttsforge"
    paths = ProjectPaths.for_root(project)
    paths.root.mkdir()
    paths.intent.touch()
    paths.profile.touch()
    speech_profile = tmp_path / "speech-replacements.toml"
    speech_profile.write_text(
        'schema = "ssmdconvert-speech-profile"\n', encoding="utf-8"
    )
    backend.saved[paths.root] = AudiobookRequest(
        source=source.resolve(),
        project=paths.root,
        chapters="2-3",
        output=source.with_suffix(".m4b"),
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        spacy="off",
        speech_profile=None,
        pause_timing="engaging",
    )
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        _retention_only_prompt,
    )

    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--project", str(project)],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert backend.saved[paths.root].chapters == "2-3"
    assert backend.render_request is not None
    assert backend.render_request[1].chapters == "2-3"
    assert backend.render_request[1].speech_profile is None


def test_interactive_fresh_project_can_choose_a_new_chapter_scope(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    profile = tmp_path / "speech-replacements.toml"
    profile.write_text('schema = "ssmdconvert-speech-profile"\n', encoding="utf-8")
    backend = _Backend()
    normal_paths = ProjectPaths.for_source(source)
    normal_paths.root.mkdir()
    normal_paths.intent.touch()
    normal_paths.profile.touch()
    backend.saved[normal_paths.root] = AudiobookRequest(
        source=source.resolve(), chapters="2-3", output=source.with_suffix(".m4b")
    )

    def prompt(text: str, **kwargs: object) -> str:
        if text.startswith("Chapters to include"):
            return "1-2"
        if text == "Speech replacement profile":
            return "2"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--fresh"],
        mode=_interactive_mode(),
    )

    fresh_paths = ProjectPaths.for_root(tmp_path / "book.fresh.ttsforge")
    assert result.exit_code == 0, result.output
    assert backend.saved[normal_paths.root].chapters == "2-3"
    assert backend.saved[fresh_paths.root].chapters == "1-2"
    assert backend.saved[normal_paths.root].speech_profile is None
    assert backend.saved[fresh_paths.root].speech_profile == profile


@pytest.mark.parametrize(
    ("flag", "json_mode"), [("--non-interactive", False), ("--json", True)]
)
def test_noninteractive_modes_never_prompt_or_autoselect_speech_profiles(
    monkeypatch, tmp_path: Path, flag: str, json_mode: bool
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    profile = tmp_path / "speech-replacements.toml"
    profile.write_text('schema = "ssmdconvert-speech-profile"\n', encoding="utf-8")
    backend = _Backend()
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda *args, **kwargs: pytest.fail(
            "non-interactive conversion must not prompt"
        ),
    )
    mode = InteractionMode(
        interactive=False,
        json=json_mode,
        live_progress=False,
        confirm=False,
    )

    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), flag],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    assert backend.saved[ProjectPaths.for_source(source).root].chapters == "all"
    assert backend.saved[ProjectPaths.for_source(source).root].speech_profile is None


def test_explicit_invalid_chapters_fail_before_persistence_or_preflight(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda *args, **kwargs: pytest.fail(
            "invalid explicit chapters must not prompt"
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--chapters", "9", "--json"],
    )

    assert result.exit_code == 1
    assert "Chapter 9 exceeds total chapters (4)" in result.output
    assert not any(call[0] in {"save", "inspect", "render"} for call in backend.calls)


def test_chapter_chooser_rejects_empty_inventory_before_prompt(monkeypatch) -> None:
    backend = _Backend()
    inspection = replace(backend.inspect_source(Path("book.epub")), chapters=())
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda *args, **kwargs: pytest.fail("empty chapter inventory must not prompt"),
    )

    with pytest.raises(ValueError, match="No chapters were discovered"):
        cli_app.choose_chapters(inspection, Console(file=StringIO()))


def test_speech_profile_menu_selects_detected_profile_by_number(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    profile = tmp_path / "speech-replacements.toml"
    profile.write_text('schema = "ssmdconvert-speech-profile"\n', encoding="utf-8")
    monkeypatch.setattr(cli_app.typer, "prompt", lambda *args, **kwargs: "2")

    selected = cli_app._prompt_speech_profile(None, directory=tmp_path)

    output = capsys.readouterr().out
    assert selected == profile
    assert "  1. none" in output
    assert "  2. speech-replacements.toml  [detected]" in output


def test_speech_profile_menu_defaults_to_none(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    (tmp_path / "profile.toml").write_text(
        'schema = "ssmdconvert-speech-profile"\n', encoding="utf-8"
    )
    prompts: list[tuple[str, str]] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append((text, str(kwargs["default"])))
        return str(kwargs["default"])

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    assert cli_app._prompt_speech_profile(None, directory=tmp_path) is None
    assert prompts == [("Speech replacement profile", "1")]
    assert "  1. none" in capsys.readouterr().out


def test_speech_profile_menu_custom_path_expands_home(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "profile.toml").write_text(
        'schema = "ssmdconvert-speech-profile"\n', encoding="utf-8"
    )
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    responses = iter(("3", "~/custom.toml"))
    monkeypatch.setattr(
        cli_app.typer, "prompt", lambda *args, **kwargs: next(responses)
    )

    selected = cli_app._prompt_speech_profile(None, directory=tmp_path)
    assert selected == home / "custom.toml"


def test_speech_profile_menu_offers_custom_path_without_detected_profiles(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    responses = iter(("2", "../profiles/custom.toml"))
    monkeypatch.setattr(
        cli_app.typer, "prompt", lambda *args, **kwargs: next(responses)
    )

    assert cli_app._prompt_speech_profile(None, directory=tmp_path) == Path(
        "../profiles/custom.toml"
    )
    output = capsys.readouterr().out
    assert "  1. none" in output
    assert "  2. enter custom path..." in output


def test_speech_profile_menu_accepts_direct_path_text(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        cli_app.typer, "prompt", lambda *args, **kwargs: "../profiles/custom.toml"
    )

    assert cli_app._prompt_speech_profile(None, directory=tmp_path) == Path(
        "../profiles/custom.toml"
    )


def test_speech_profile_menu_uses_detected_default_without_duplicate(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    profile = tmp_path / "profile.toml"
    profile.write_text('schema = "ssmdconvert-speech-profile"\n', encoding="utf-8")
    prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append(str(kwargs["default"]))
        return str(kwargs["default"])

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    assert cli_app._prompt_speech_profile(profile, directory=tmp_path) == profile
    assert prompts == ["2"]
    assert capsys.readouterr().out.count("profile.toml") == 1


def test_speech_profile_menu_uses_unlisted_current_default(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    current = Path("../profiles/current.toml")
    prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append(str(kwargs["default"]))
        return str(kwargs["default"])

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    assert cli_app._prompt_speech_profile(current, directory=tmp_path) == current
    assert prompts == ["2"]
    output = capsys.readouterr().out
    assert f"  2. {current}  [current]" in output
    assert "  3. enter custom path..." in output


def test_speech_profile_menu_accepts_none_text(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli_app.typer, "prompt", lambda *args, **kwargs: "NONE")

    assert cli_app._prompt_speech_profile(None, directory=tmp_path) is None


def test_speech_profile_menu_rejects_out_of_range_number(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "profile.toml").write_text(
        'schema = "ssmdconvert-speech-profile"\n', encoding="utf-8"
    )
    monkeypatch.setattr(cli_app.typer, "prompt", lambda *args, **kwargs: "9")

    with pytest.raises(InputValidationError, match="from 1 to 3"):
        cli_app._prompt_speech_profile(None, directory=tmp_path)


def test_new_interactive_setup_discovers_profile_in_source_parent(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    profile = tmp_path / "speech-replacements.toml"
    profile.write_text('schema = "ssmdconvert-speech-profile"\n', encoding="utf-8")
    backend = _Backend()

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Speech replacement profile":
            return "2"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert backend.saved[ProjectPaths.for_source(source).root].speech_profile == profile


def test_explicit_speech_profile_skips_discovery_and_prompt(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    explicit_profile = tmp_path / "manual.toml"
    backend = _Backend()

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Speech replacement profile":
            pytest.fail("explicit speech profile must suppress the selection prompt")
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    monkeypatch.setattr(
        cli_app,
        "discover_speech_replacement_profiles",
        lambda directory: pytest.fail(
            "explicit speech profile must suppress discovery"
        ),
    )
    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--speech-profile", str(explicit_profile)],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    saved = backend.saved[ProjectPaths.for_source(source).root]
    assert saved.speech_profile == explicit_profile


@pytest.mark.parametrize("live_progress", [False, True])
def test_convert_passes_chapter_context_and_completion_elapsed(
    monkeypatch, tmp_path: Path, live_progress: bool
) -> None:
    _ProgressSpy.instances.clear()
    monkeypatch.setattr(cli_app, "LiveReadioProgress", _ProgressSpy)
    monkeypatch.setattr(cli_app, "LineReadioProgress", _ProgressSpy)
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    mode = InteractionMode(
        interactive=False,
        json=False,
        live_progress=live_progress,
        confirm=False,
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--chapters",
            "2-4",
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
        ],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    progress = _ProgressSpy.instances[0]
    assert len(progress.chapters) == 4
    assert progress.chapters[1].title == "Arrival"
    assert progress.selected_chapters == "2-4"
    if live_progress:
        assert progress.workflow is not None
    assert progress.close_calls == [True]
    assert "Elapsed: 02:05" in output.getvalue()


def test_convert_closes_progress_as_failed_without_completion_summary(
    monkeypatch, tmp_path: Path
) -> None:
    _ProgressSpy.instances.clear()
    monkeypatch.setattr(cli_app, "LineReadioProgress", _ProgressSpy)
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    backend.render_error = WorkflowFailureError(
        "renderer failed", category="render-stage failure"
    )
    mode = InteractionMode(
        interactive=False,
        json=False,
        live_progress=False,
        confirm=False,
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--language",
            "en-US",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
        ],
        mode=mode,
    )

    assert result.exit_code == 1
    assert "Error (render-stage failure)" in result.output
    assert _ProgressSpy.instances[0].close_calls == [False]
    assert "Audiobook created" not in output.getvalue()


def _create_cli_base_setup(
    backend: _Backend, source: Path, tmp_path: Path, **saved_updates: object
) -> None:
    paths = ProjectPaths.for_source(source)
    paths.root.mkdir()
    paths.intent.touch()
    paths.profile.touch()
    backend.saved[paths.root] = AudiobookRequest(
        source=source.resolve(),
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        chapters="2-3",
        output=tmp_path / "book.m4b",
        spacy="off",
        speech_profile=Path("speech.toml"),
        pause_timing="engaging",
        **saved_updates,
    )


def test_convert_explicit_completed_variant_returns_without_render(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    output = backend.saved[ProjectPaths.for_source(source).root].output
    assert output is not None
    output.touch()
    backend.workflow_steps = (
        WorkflowStepView(
            "export", "audioexport", "reuse", None, "Existing output", "complete"
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--variant", "primary", "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["already_complete"] is True
    assert payload["narration_id"] == "primary"
    assert not any(call[0] == "render" for call in backend.calls)


def test_convert_requires_variant_selection_for_ambiguous_noninteractive_project(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    root = ProjectPaths.for_source(source).root
    variant = ProjectPaths.for_variant(root, "another-voice")
    variant.intent.parent.mkdir(parents=True)
    variant.intent.touch()
    variant.profile.touch()

    result = _invoke(monkeypatch, backend, ["convert", str(source), "--json"])

    assert result.exception is not None
    assert "--variant" in str(result.exception)
    assert not any(call[0] == "render" for call in backend.calls)


def test_convert_accepts_explicit_baseline_for_new_variant(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    root = ProjectPaths.for_source(source).root
    existing_variant = ProjectPaths.for_variant(root, "another-voice")
    existing_variant.intent.parent.mkdir(parents=True)
    existing_variant.intent.touch()
    existing_variant.profile.touch()

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--new-variant",
            "--baseline",
            "primary",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--voice",
            "voice-b",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["configuration_variant"] is not None
    assert backend.render_request is not None
    assert backend.render_request[1].voice == "voice-b"


def test_existing_project_menu_defaults_to_resume_when_no_complete_output(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    prompts: list[tuple[str, object]] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append((text, kwargs.get("default")))
        if text == "Choice" or text.startswith("Narration to resume"):
            return str(kwargs["default"])
        if text == "Audio retention":
            return str(kwargs["default"])
        pytest.fail(f"unexpected setup prompt: {text}")

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source)],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert ("Choice", "2") in prompts
    assert any(
        text.startswith("Narration to resume") and default == "primary"
        for text, default in prompts
    )
    assert backend.render_request is not None
    assert backend.render_request[0].variant_key is None


def test_existing_project_menu_defaults_to_new_when_output_is_complete(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    output = backend.saved[ProjectPaths.for_source(source).root].output
    assert output is not None
    output.touch()
    backend.workflow_steps = (
        WorkflowStepView(
            "export", "audioexport", "reuse", None, "Existing output", "complete"
        ),
    )
    prompts: list[tuple[str, object]] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append((text, kwargs.get("default")))
        if text == "Choice" or text == "Audio retention":
            return str(kwargs["default"])
        if text.startswith("Voices for"):
            return "2"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source)],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert ("Choice", "1") in prompts
    assert backend.render_request is not None
    assert backend.render_request[0].variant_key is not None
    assert backend.render_request[1].voice == "voice-b"


def test_cancelled_new_variant_removes_unrendered_draft(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            return str(kwargs["default"])
        if text.startswith("Voices for"):
            return "2"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    monkeypatch.setattr(cli_app.typer, "confirm", lambda *_args, **_kwargs: False)
    mode = InteractionMode(
        interactive=True, json=False, live_progress=False, confirm=True
    )
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--new-variant"],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    assert "unrendered narration draft was removed" in result.output
    variants_root = ProjectPaths.for_source(source).root / "variants"
    assert not any(variants_root.glob("*/render.readio.toml"))
    assert not any(call[0] == "render" for call in backend.calls)


def test_narration_render_passes_export_rebuild_to_selected_variant(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    service = AudiobookApplicationService(backend)
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))
    _, narrations = cli_app._narration_service()
    project = ProjectPaths.for_source(source)
    variant = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    backend.workflow_steps = (
        WorkflowStepView(
            "convert", "readio", "reuse", None, "Shared source", "complete"
        ),
        WorkflowStepView(
            "compile", "utterplan", "reuse", None, "Shared plan", "complete"
        ),
        WorkflowStepView(
            "render_plan", "utterplan", "reuse", None, "Existing plan", "complete"
        ),
        WorkflowStepView(
            "render", "voicerender", "reuse", None, "Matching audio", "complete"
        ),
        WorkflowStepView(
            "compose", "audiocompose", "reuse", None, "Existing composition", "complete"
        ),
        WorkflowStepView(
            "export", "audioexport", "execute", None, "Requested export", "ready"
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "narration",
            "render",
            str(project.root),
            variant.id,
            "--rebuild-from",
            "export",
            "--replace-output",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["rebuild_from"] == "export"
    assert backend.render_request is not None
    rendered_paths, rendered_request = backend.render_request
    assert rendered_paths.variant_key == variant.id
    assert rendered_request.voice == "voice-b"
    assert rendered_request.rebuild_from == "export"
    assert rendered_request.replace_output is True
    workflow_steps = payload["workflow"]["steps"]
    assert {step["stage"]: step["action"] for step in workflow_steps} == {
        "convert": "reuse",
        "compile": "reuse",
        "render_plan": "reuse",
        "render": "reuse",
        "compose": "reuse",
        "export": "execute",
    }
    assert payload["result"]["executed_stages"] == ["export"]
    assert payload["result"]["reused_stages"] == [
        "convert",
        "compile",
        "render_plan",
        "render",
        "compose",
    ]


def test_interrupted_narration_render_resumes_same_variant(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    service = AudiobookApplicationService(backend)
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))
    _, narrations = cli_app._narration_service()
    project = ProjectPaths.for_source(source)
    variant = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    variant_paths = ProjectPaths.for_variant(project.root, variant.id)
    intent_before = variant_paths.intent.read_bytes()
    profile_before = variant_paths.profile.read_bytes()
    backend.render_error = WorkflowFailureError(
        "simulated interrupted render", category="render-stage failure"
    )
    args = ["narration", "render", str(project.root), variant.id, "--json"]

    failed = _invoke(monkeypatch, backend, args)
    assert failed.exit_code == 1
    assert backend.render_request is not None
    assert backend.render_request[0].variant_key == variant.id

    backend.render_error = None
    resumed = _invoke(monkeypatch, backend, args)

    assert resumed.exit_code == 0, resumed.output
    assert backend.render_request is not None
    assert backend.render_request[0].variant_key == variant.id
    assert variant_paths.intent.read_bytes() == intent_before
    assert variant_paths.profile.read_bytes() == profile_before


def test_narration_export_rebuild_stops_before_readio_planned_synthesis(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    service = AudiobookApplicationService(backend)
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))
    _, narrations = cli_app._narration_service()
    project = ProjectPaths.for_source(source)
    variant = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    backend.workflow_steps = (
        WorkflowStepView(
            "render", "voicerender", "execute", None, "Missing retained audio", "ready"
        ),
        WorkflowStepView(
            "export", "audioexport", "execute", None, "Requested export", "ready"
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "narration",
            "render",
            str(project.root),
            variant.id,
            "--rebuild-from",
            "export",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "Re-export needs retained speech audio" in result.output
    assert not any(call[0] == "render" for call in backend.calls)


def test_existing_project_menu_cancel_does_not_save_or_render(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    saved_calls = len([call for call in backend.calls if call[0] == "save"])

    def prompt(text: str, **kwargs: object) -> str:
        return "0" if text == "Choice" else _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source)],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert "Cancelled. No changes were made." in result.output
    assert len([call for call in backend.calls if call[0] == "save"]) == saved_calls
    assert not any(call[0] == "render" for call in backend.calls)


def test_interactive_new_variant_reselects_synthesis_only(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append(text)
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--new-variant"],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert any(text.startswith("Engines for") for text in prompts)
    assert any(text.startswith("Engine-a targets for en-US") for text in prompts)
    assert any(text.startswith("Voices for en-US / target-a") for text in prompts)
    assert not any(text == "Language" for text in prompts)
    assert not any(text.startswith("Chapters to include") for text in prompts)
    assert "spaCy model" not in prompts
    assert "Speech replacement profile" not in prompts
    assert not any(text.startswith("Pause timing") for text in prompts)
    saved = backend.saved[ProjectPaths.for_source(source).root]
    assert saved.engine == "engine-a"
    assert saved.target == "target-a"
    assert saved.voice == "voice-a"
    assert saved.pause_timing == "engaging"


def test_interactive_new_variant_explicit_selectors_suppress_their_prompts(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    prompts: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        prompts.append(text)
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--new-variant",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--voice",
            "voice-a",
        ],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert not any(text.startswith("Engines for") for text in prompts)
    assert not any(text.startswith("Engine-a targets for en-US") for text in prompts)
    assert not any(text.startswith("Voices for en-US / target-a") for text in prompts)


def test_noninteractive_new_variant_requires_synthesis_selectors(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)

    result = _invoke(
        monkeypatch, backend, ["convert", str(source), "--new-variant", "--json"]
    )

    assert result.exit_code == 1
    assert "requires explicit --engine and --target" in result.output
    assert not any(call[0] == "save" for call in backend.calls)


def test_noninteractive_new_variant_requires_voice_for_named_voice_target(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    backend.list_targets = lambda **kwargs: (
        readio_api.TargetInfo(
            id="target-a",
            languages=("en-US",),
            status="ready",
            runtime_available=True,
            default_voice=None,
            voice_count=1,
            qualities=(),
            voice_mode="named",
            sample_rate=24000,
            features=("named_voices",),
            reference_only=False,
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--new-variant",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--json",
        ],
    )

    assert result.exit_code == 1
    assert "requires --voice for target 'target-a'" in result.output
    assert not any(call[0] == "save" for call in backend.calls)


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--fresh"],
        ["--rebuild-from", "convert"],
        ["--rebuild-from", "compile"],
    ],
)
def test_new_variant_rejects_incompatible_flags(
    monkeypatch, tmp_path: Path, extra_args: list[str]
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--new-variant", *extra_args],
    )

    assert result.exit_code == 2
    assert "cannot be combined" in result.output
    assert backend.calls == []


def test_info_lists_valid_and_malformed_alternate_variants(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    root = ProjectPaths.for_source(source).root
    valid_paths = ProjectPaths.for_variant(root, "valid-key")
    valid_paths.setup_root.mkdir(parents=True)
    valid_paths.intent.touch()
    valid_paths.profile.touch()
    incomplete = root / "variants" / "incomplete-key"
    incomplete.mkdir()
    (incomplete / "render.readio.toml").touch()
    malformed_paths = ProjectPaths.for_variant(root, "malformed-key")
    malformed_paths.setup_root.mkdir()
    malformed_paths.intent.touch()
    malformed_paths.profile.touch()
    load_setup = backend.load_setup

    def load_variant(paths: ProjectPaths) -> AudiobookRequest:
        if paths.variant_key == "malformed-key":
            raise ValueError("invalid profile")
        return load_setup(paths)

    backend.load_setup = load_variant
    result = _invoke(monkeypatch, backend, ["info", str(source), "--json"])

    assert result.exit_code == 0, result.output
    variants = json.loads(result.stdout)["variants"]
    assert [variant["variant_key"] for variant in variants] == [
        "incomplete-key",
        "malformed-key",
        "valid-key",
    ]
    assert "Incomplete setup" in variants[0]["error"]
    assert "invalid profile" in variants[1]["error"]
    assert variants[2]["engine"] == "engine-a"
    assert variants[2]["target"] == "target-a"
    assert variants[2]["voice"] == "voice-a"

    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    human_result = _invoke(monkeypatch, backend, ["info", str(source)])
    assert human_result.exit_code == 0, human_result.output
    rendered = output.getvalue()
    assert "Variants:" in rendered
    assert "valid-key" in rendered
    assert "invalid profile" in rendered


def test_new_variant_keeps_config_and_readio_variants_distinct_in_output(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    backend.workflow_variant = "specialist-variant"
    backend.result_variant = "specialist-variant"
    args = [
        "convert",
        str(source),
        "--new-variant",
        "--engine",
        "engine-a",
        "--target",
        "target-a",
        "--voice",
        "voice-b",
    ]

    json_result = _invoke(monkeypatch, backend, [*args, "--json"])

    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.stdout)
    configuration_variant = payload["configuration_variant"]
    assert configuration_variant
    assert payload["workflow"]["variant"] == "specialist-variant"
    assert payload["result"]["variant"] == "specialist-variant"
    assert configuration_variant != "specialist-variant"

    human_source = tmp_path / "human-book.epub"
    human_source.touch()
    human_backend = _Backend()
    _create_cli_base_setup(human_backend, human_source, tmp_path)
    human_backend.workflow_variant = "specialist-variant"
    human_backend.result_variant = "specialist-variant"
    human_args = [*args]
    human_args[1] = str(human_source)
    output = StringIO()
    monkeypatch.setattr(
        cli_app,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )
    mode = InteractionMode(
        interactive=False, json=False, live_progress=False, confirm=False
    )
    human_result = _invoke(monkeypatch, human_backend, human_args, mode=mode)
    assert human_result.exit_code == 0, human_result.output
    assert human_backend.render_request is not None
    assert human_backend.render_request[0].variant_key is not None
    rendered = output.getvalue()
    assert "Config variant:" in rendered
    assert "Render variant: specialist-variant" in rendered
    assert "Output: " in rendered


def test_reported_two_output_variant_scenario_preserves_base_artifacts(
    monkeypatch, tmp_path: Path
) -> None:
    class WritingBackend(_Backend):
        def render(self, request: object, *, on_progress=None) -> ConversionResultView:
            paths, selected = request  # type: ignore[misc]
            self.saved_render_paths = paths
            assert selected.output is not None
            selected.output.write_bytes(b"alternate audiobook")
            Path(f"{selected.output}.audioexport.json").write_text(
                "alternate export identity", encoding="utf-8"
            )
            return super().render(request, on_progress=on_progress)

    source = tmp_path / "Platform Decay - Martha Wells.epub"
    source.touch()
    backend = WritingBackend()
    _create_cli_base_setup(backend, source, tmp_path)
    base_paths = ProjectPaths.for_source(source)
    base_output = tmp_path / "Platform Decay - Martha Wells.m4b"
    base_sidecar = Path(f"{base_output}.audioexport.json")
    base_output.write_bytes(b"original audiobook")
    base_sidecar.write_text("original export identity", encoding="utf-8")
    base_paths.intent.write_bytes(b"original intent")
    base_paths.profile.write_bytes(b"original profile")
    original_artifacts = (
        base_output.read_bytes(),
        base_sidecar.read_bytes(),
        base_paths.intent.read_bytes(),
        base_paths.profile.read_bytes(),
    )
    backend.saved[base_paths.root] = replace(
        backend.saved[base_paths.root],
        output=base_output,
        title="Platform Decay",
        author="Martha Wells",
    )
    backend.workflow_variant = "narrator--specialist-variant"
    backend.result_variant = "narrator--specialist-variant"
    backend.workflow_steps = (
        WorkflowStepView("convert", "readio", "reuse", None, "Shared SSMD", "complete"),
        WorkflowStepView(
            "compile", "utterplan", "reuse", None, "Shared FlowPlans", "complete"
        ),
        WorkflowStepView(
            "render_plan", "utterplan", "execute", None, "New profile", "ready"
        ),
        WorkflowStepView(
            "render", "voicerender", "execute", None, "New voice", "ready"
        ),
        WorkflowStepView(
            "compose", "audiocompose", "execute", None, "New render", "ready"
        ),
        WorkflowStepView(
            "export", "audioexport", "execute", None, "New output", "ready"
        ),
    )

    result = _invoke(
        monkeypatch,
        backend,
        [
            "convert",
            str(source),
            "--new-variant",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--voice",
            "voice-b",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    variant_paths, selected = backend.render_request
    variant_key = variant_paths.variant_key
    assert variant_key
    assert variant_paths.root == base_paths.root
    assert variant_paths.bundle == base_paths.bundle
    assert variant_paths.intent.is_file()
    assert variant_paths.profile.is_file()
    assert (
        selected.output
        == tmp_path / "Platform Decay - Martha Wells_engine-a_voice-b.m4b"
    )
    assert selected.output.is_file()
    assert Path(f"{selected.output}.audioexport.json").is_file()
    assert payload["workflow"]["steps"][0]["action"] == "reuse"
    assert payload["workflow"]["steps"][1]["action"] == "reuse"
    assert payload["workflow"]["steps"][2]["action"] == "execute"
    assert payload["result"]["reused_stages"] == ["convert", "compile"]
    assert payload["result"]["variant"] == "narrator--specialist-variant"
    assert (
        base_output.read_bytes(),
        base_sidecar.read_bytes(),
        base_paths.intent.read_bytes(),
        base_paths.profile.read_bytes(),
    ) == original_artifacts


def test_metadata_cli_persists_overrides_and_reports_validation(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    paths.root.mkdir()
    paths.intent.touch()
    paths.profile.touch()
    backend.saved[paths.root] = AudiobookRequest(
        source=source.resolve(),
        project=paths.root,
        output=tmp_path / "book.m4b",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
    )

    updated = _invoke(
        monkeypatch,
        backend,
        [
            "metadata",
            "set",
            str(paths.root),
            "--title",
            "Override title",
            "--year",
            "2024",
            "--json",
        ],
    )
    validated = _invoke(
        monkeypatch,
        backend,
        ["metadata", "validate", str(paths.root), "--json"],
    )

    assert updated.exit_code == 0, updated.output
    assert json.loads(updated.output)["effective"]["title"] == "Override title"
    assert validated.exit_code == 0, validated.output
    assert json.loads(validated.output)["valid"] is True


def test_chapter_cli_reports_project_selection_without_changing_it(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    paths = ProjectPaths.for_root(tmp_path / "book.ttsforge")
    paths.root.mkdir()
    paths.intent.touch()
    paths.profile.touch()
    backend.saved[paths.root] = AudiobookRequest(
        source=source.resolve(),
        project=paths.root,
        chapters="1-2",
        output=tmp_path / "book.m4b",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
    )

    listed = _invoke(monkeypatch, backend, ["chapters", "list", str(source), "--json"])
    status = _invoke(
        monkeypatch, backend, ["chapters", "status", str(paths.root), "--json"]
    )
    selected = _invoke(
        monkeypatch,
        backend,
        ["chapters", "select", str(paths.root), "1-2", "--json"],
    )
    rejected = _invoke(
        monkeypatch,
        backend,
        ["chapters", "select", str(paths.root), "3", "--json"],
    )

    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)[0]["title"] == "Opening"
    assert status.exit_code == 0, status.output
    assert [item["selected"] for item in json.loads(status.output)] == [
        True,
        True,
        False,
        False,
    ]
    assert selected.exit_code == 0, selected.output
    assert json.loads(selected.output)["selection"] == "1-2"
    assert rejected.exit_code == 2
    assert backend.saved[paths.root].chapters == "1-2"


def test_check_cli_preserves_json_report_and_failure_exit_code(
    monkeypatch, tmp_path: Path
) -> None:
    project = tmp_path / "book.ttsforge"
    backend = _Backend()
    report = AudiobookQcReport(
        project=project,
        narration_id="primary",
        passed=False,
        findings=(
            QcFinding(
                id="metadata.year_invalid",
                severity="error",
                section="metadata",
                message="Audiobook year must contain four digits.",
            ),
        ),
    )

    class _Qc:
        def __init__(self, audiobook: object, narrations: object) -> None:
            pass

        def check(self, paths: ProjectPaths, narration_id: str | None = None):
            assert paths.root == project
            assert narration_id == "primary"
            return report

    monkeypatch.setattr(cli_app, "QcApplicationService", _Qc)
    result = _invoke(
        monkeypatch,
        backend,
        ["check", str(project), "--narration", "primary", "--json"],
    )

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["passed"] is False
    assert payload["findings"][0]["id"] == "metadata.year_invalid"


@pytest.mark.parametrize(
    ("existing_project", "expected_default"),
    [(False, "1"), (True, "3")],
)
def test_interactive_retention_defaults_for_new_and_existing_projects(
    monkeypatch, tmp_path: Path, existing_project: bool, expected_default: str
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    paths = ProjectPaths.for_source(source)
    if existing_project:
        _create_cli_base_setup(backend, source, tmp_path)

    defaults: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            defaults.append(str(kwargs["default"]))
            return str(kwargs["default"])
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--project", str(paths.root)]
        if existing_project
        else _interactive_convert_args(source),
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert defaults == [expected_default]


def test_interactive_retention_prompt_uses_saved_choice_on_each_run(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    paths = ProjectPaths.for_source(source)
    cli_app.save_retention_preference(paths.root, "rendered")
    defaults: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            defaults.append(str(kwargs["default"]))
            return "1"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    monkeypatch.setattr(cli_app.typer, "confirm", lambda *_args, **_kwargs: True)
    mode = replace(_interactive_mode(), confirm=True)

    for _ in range(2):
        result = _invoke(
            monkeypatch,
            backend,
            ["convert", str(source), "--project", str(paths.root)],
            mode=mode,
        )
        assert result.exit_code == 0, result.output

    assert defaults == ["2", "1"]
    assert cli_app.load_retention_preference(paths.root) == "final"
    assert backend.render_request is not None
    assert backend.render_request[1].retention_policy == "final"
    assert sum(call[0] == "render" for call in backend.calls) == 2


def test_interactive_retention_prompt_precedes_cached_final_reuse(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    paths = ProjectPaths.for_source(source)
    cli_app.save_retention_preference(paths.root, "rendered")
    events: list[str] = []
    original_render = backend.render

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            events.append("prompt")
            return str(kwargs["default"])
        return _setup_prompt(text, **kwargs)

    def render(request: object, *, on_progress=None) -> ConversionResultView:
        events.append("render")
        result = original_render(request, on_progress=on_progress)
        return replace(result, executed_stages=(), reused_stages=("export",))

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    monkeypatch.setattr(backend, "render", render)
    result = _invoke(
        monkeypatch,
        backend,
        ["convert", str(source), "--project", str(paths.root), "--yes"],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert events == ["prompt", "render"]
    assert "Existing audiobook verified and reused" in result.output
    assert "Audio retention: Keep rendered speech" in result.output


def test_noninteractive_policy_precedence_and_persistence(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda *_args, **_kwargs: pytest.fail(
            "noninteractive conversion must not prompt"
        ),
    )
    mode = InteractionMode(False, False, False, False)
    result = _invoke(
        monkeypatch,
        backend,
        [
            *_interactive_convert_args(source),
            "--non-interactive",
            "--keep-audio",
            "final",
        ],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    paths = ProjectPaths.for_source(source)
    assert cli_app.load_retention_preference(paths.root) == "final"
    assert backend.render_request is not None
    assert backend.render_request[1].retention_policy == "final"

    second_source = tmp_path / "second.epub"
    second_source.touch()
    second_backend = _Backend()
    fallback = _invoke(
        monkeypatch,
        second_backend,
        [
            *_interactive_convert_args(second_source),
            "--non-interactive",
        ],
        mode=mode,
    )

    assert fallback.exit_code == 0, fallback.output
    second_paths = ProjectPaths.for_source(second_source)
    assert cli_app.load_retention_preference(second_paths.root) is None
    assert second_backend.render_request is not None
    assert second_backend.render_request[1].retention_policy == "all"


def test_interactive_dry_run_does_not_render_or_save_retention(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            return "2"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--dry-run"],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert "Audio retention: Keep rendered speech" in result.output
    assert "no rendering, export, cleanup, or preference changes" in result.output
    assert (
        cli_app.load_retention_preference(ProjectPaths.for_source(source).root) is None
    )
    assert not any(call[0] == "render" for call in backend.calls)


def test_noninteractive_dry_run_uses_explicit_policy_without_saving(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    monkeypatch.setattr(
        cli_app.typer,
        "prompt",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not prompt"),
    )
    mode = InteractionMode(False, True, False, False)
    result = _invoke(
        monkeypatch,
        backend,
        [
            *_interactive_convert_args(source),
            "--non-interactive",
            "--dry-run",
            "--keep-audio",
            "final",
            "--json",
        ],
        mode=mode,
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["dry_run"] is True
    assert payload["retention_policy"] == "final"
    assert payload["cleanup_estimate_bytes"] is None
    assert (
        cli_app.load_retention_preference(ProjectPaths.for_source(source).root) is None
    )
    assert not any(call[0] == "render" for call in backend.calls)


def test_cancelled_interactive_conversion_does_not_save_retention(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    monkeypatch.setattr(cli_app.typer, "prompt", _setup_prompt)
    monkeypatch.setattr(cli_app.typer, "confirm", lambda *_args, **_kwargs: False)

    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=replace(_interactive_mode(), confirm=True),
    )

    assert result.exit_code == 0, result.output
    assert (
        cli_app.load_retention_preference(ProjectPaths.for_source(source).root) is None
    )
    assert not any(call[0] == "render" for call in backend.calls)


def test_explicit_policy_prefills_interactive_prompt_even_with_yes(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    defaults: list[str] = []

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            defaults.append(str(kwargs["default"]))
            return "3"
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        [*_interactive_convert_args(source), "--keep-audio", "final", "--yes"],
        mode=_interactive_mode(),
    )

    assert result.exit_code == 0, result.output
    assert defaults == ["1"]
    assert (
        cli_app.load_retention_preference(ProjectPaths.for_source(source).root) == "all"
    )
    assert backend.render_request is not None
    assert backend.render_request[1].retention_policy == "all"


def test_eof_during_retention_prompt_aborts_without_saving(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()

    def prompt(text: str, **kwargs: object) -> str:
        if text == "Audio retention":
            raise EOFError
        return _setup_prompt(text, **kwargs)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)
    result = _invoke(
        monkeypatch,
        backend,
        _interactive_convert_args(source),
        mode=_interactive_mode(),
    )

    assert result.exit_code != 0
    assert "Audio retention selection aborted." in result.output
    assert (
        cli_app.load_retention_preference(ProjectPaths.for_source(source).root) is None
    )
    assert not any(call[0] == "render" for call in backend.calls)


def test_retention_prompt_retries_invalid_choice(monkeypatch, capsys) -> None:
    answers = iter(("invalid", "2"))

    def prompt(text: str, **kwargs: object) -> str:
        assert text == "Audio retention"
        del kwargs
        return next(answers)

    monkeypatch.setattr(cli_app.typer, "prompt", prompt)

    assert cli_app._prompt_audio_retention("all") == "rendered"
    assert "Choose 1, 2, or 3." in capsys.readouterr().out


def test_completion_reports_retention_outcomes_and_reclaimed_bytes() -> None:
    output = StringIO()
    result = ConversionResultView(
        output=Path("book.m4b"),
        workspace=None,
        workspace_mode="bundle",
        executed_stages=("export",),
        reused_stages=(),
        retention={
            "policy": "final",
            "status": "partial",
            "bytes_unlinked": 1024,
            "events": [
                {"status": "pruned"},
                {"status": "pruned"},
                {"status": "protected"},
                {"status": "failed"},
            ],
        },
    )

    cli_app.render_completion(
        result, Console(file=output, width=120), retention_policy="all"
    )

    summary = output.getvalue()
    assert "Audio retention: Final audiobook only" in summary
    assert "Intermediate audio: 2 files removed" in summary
    assert "Storage reclaimed: ~1.00 KiB" in summary
    assert "Protected artifacts: 1" in summary
    assert "Cleanup failures: 1" in summary


def test_completion_reports_reused_final_output_as_verified() -> None:
    output = StringIO()
    result = ConversionResultView(
        output=Path("book.m4b"),
        workspace=None,
        workspace_mode="bundle",
        executed_stages=(),
        reused_stages=("export",),
    )

    cli_app.render_completion(result, Console(file=output, width=120))

    summary = output.getvalue()
    assert "Existing audiobook verified and reused" in summary
    assert "Output verification: Passed" in summary


@pytest.mark.parametrize(
    ("message", "category", "package", "stage", "expected_hint"),
    [
        (
            "ffmpeg executable is missing",
            "workflow preflight failure",
            "audioexport",
            "export",
            True,
        ),
        (
            "selected engine is not runnable",
            "workflow preflight failure",
            "voicerender",
            "preflight",
            True,
        ),
        (
            "temporary renderer failure",
            "render-stage failure",
            "voicerender",
            "render",
            False,
        ),
    ],
)
def test_convert_doctor_hint_is_narrow_and_human_only(
    monkeypatch,
    tmp_path: Path,
    message: str,
    category: str,
    package: str,
    stage: str,
    expected_hint: bool,
) -> None:
    source = tmp_path / "book.epub"
    source.touch()
    backend = _Backend()
    _create_cli_base_setup(backend, source, tmp_path)
    backend.render_error = WorkflowFailureError(
        message, category=category, package=package, stage=stage
    )

    human = _invoke(monkeypatch, backend, ["convert", str(source), "--yes"])

    hint = "Run `ttsforge doctor` to check engine and FFmpeg prerequisites."
    assert human.exit_code == 1
    assert (hint in human.output) is expected_hint

    json_source = tmp_path / "json-book.epub"
    json_source.touch()
    json_backend = _Backend()
    _create_cli_base_setup(json_backend, json_source, tmp_path)
    json_backend.render_error = WorkflowFailureError(
        message, category=category, package=package, stage=stage
    )
    structured = _invoke(
        monkeypatch,
        json_backend,
        ["convert", str(json_source), "--yes", "--json"],
    )

    assert structured.exit_code == 1
    assert hint not in structured.output
