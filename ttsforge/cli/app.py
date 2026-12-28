"""Audiobook-focused CLI over Readio's public workflow gateway."""

from __future__ import annotations

import json
import signal
import sys
import traceback
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar, cast

import typer
from rich.console import Console
from rich.table import Table
from typer.main import get_command

from ..application.catalog_service import CatalogApplicationService
from ..application.chapters import ChapterApplicationService
from ..application.conversion import ConversionCoordinator, PreparedConversion
from ..application.errors import (
    ApplicationError,
    InputValidationError,
    OperationConflictError,
    WorkflowFailureError,
)
from ..application.library import LibraryApplicationService
from ..application.metadata import MetadataApplicationService
from ..application.models import (
    AudiobookQcReport,
    AudiobookRequest,
    BookInspectionView,
    ChapterStatusView,
    ConversionResultView,
    InputOverrides,
    NarrationId,
    NarrationView,
    PreflightView,
    ProjectPaths,
    ProjectVariantView,
    PronunciationSelection,
    RetentionPolicy,
    SetupPreparation,
    SpacyModelView,
    WorkflowPlanView,
)
from ..application.narrations import NarrationApplicationService
from ..application.preview import PreviewApplicationService, PreviewRequest
from ..application.qc import QcApplicationService
from ..application.resources import ResourceApplicationService
from ..application.retention import (
    load_retention_preference,
    save_retention_preference,
)
from ..application.service import AudiobookApplicationService
from ..application.speech_profiles import discover_speech_replacement_profiles
from ..runtime import runtime_doctor, runtime_status, verify_runtime
from ..runtime.audiobook_diagnostics import (
    AudiobookDiagnosticReport,
    audiobook_diagnostics,
)
from .catalog import (
    CatalogChoiceView,
    TargetChoiceView,
    VoiceChoiceView,
    engine_choice_view,
    target_choice_view,
    voice_choice_view,
)
from .chapters import choose_chapters
from .interaction import InteractionMode, resolve_interaction_mode
from .presenters import (
    render_audiobook_doctor,
    render_catalog,
    render_cleanup_plan,
    render_cleanup_result,
    render_completion,
    render_dry_run_summary,
    render_preflight,
    render_source_info,
    render_source_list,
    render_storage_summary,
    render_workflow,
)
from .progress import LineReadioProgress, LiveReadioProgress, NullReadioProgress

_output = Console(stderr=False, highlight=False, markup=False)

T = TypeVar("T")
_REBUILD_STAGES = (
    "convert",
    "compile",
    "render_plan",
    "render",
    "compose",
    "export",
)


_SPACY_CHOICES = ("off", "auto", "sm", "md", "lg", "trf")
_PAUSE_TIMING_CHOICES = ("fixed", "natural", "engaging")
_SPACY_LABELS = {
    "off": "disabled",
    "auto": "installed models only",
    "sm": "small",
    "md": "medium",
    "lg": "large",
    "trf": "transformer",
}


def _version_callback(value: bool) -> None:
    if value:
        from .. import __version__

        typer.echo(f"ttsforge version {__version__}")
        raise typer.Exit()


app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="A user-friendly audiobook frontend powered by Readio.",
)
narration_app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(narration_app, name="narration")
chapters_app = typer.Typer(add_completion=False, no_args_is_help=True)
metadata_app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(chapters_app, name="chapters")
app.add_typer(metadata_app, name="metadata")
projects_app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(projects_app, name="projects")
runtime_app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(runtime_app, name="runtime")
pronunciation_app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(pronunciation_app, name="pronunciation")


@app.command(
    "library",
    context_settings={
        "allow_extra_args": True,
        "ignore_unknown_options": True,
        "help_option_names": [],
    },
)
def library_command(ctx: typer.Context) -> None:
    """Run the optional TTSForge Library addon."""
    from ..addons import AddonError, load_addon

    try:
        registration = load_addon("library")
    except AddonError as exc:
        typer.echo(f"Unable to start TTSForge Library: {exc}", err=True)
        raise typer.Exit(1) from exc

    addon_command = get_command(registration.app)
    addon_command.main(
        args=list(ctx.args), prog_name="ttsforge library", standalone_mode=True
    )


def _server_addon_command(args: list[str], *, prog_name: str) -> None:
    from ..addons import AddonError, load_addon

    try:
        registration = load_addon("server")
    except AddonError as exc:
        typer.echo(f"Unable to start TTSForge Server: {exc}", err=True)
        raise typer.Exit(1) from exc

    addon_command = get_command(registration.app)
    addon_command.main(args=args, prog_name=prog_name, standalone_mode=True)


@app.command(
    "server",
    context_settings={
        "allow_extra_args": True,
        "ignore_unknown_options": True,
        "help_option_names": [],
    },
)
def server_command(ctx: typer.Context) -> None:
    """Run the optional TTSForge Server addon."""
    _server_addon_command(list(ctx.args), prog_name="ttsforge server")


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True),
    ] = False,
) -> None:
    """Convert EPUB books using persistent TTSForge projects."""
    del version


@app.command("doctor")
def doctor_command(
    engine: Annotated[
        str | None, typer.Option("--engine", help="Limit checks to one engine.")
    ] = None,
    target: Annotated[
        str | None,
        typer.Option("--target", help="Limit checks to one target; requires --engine."),
    ] = None,
    language: Annotated[
        str | None,
        typer.Option("--language", help="Limit voice checks to one language."),
    ] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect local audiobook render prerequisites without running synthesis."""
    for value, name in (
        (engine, "--engine"),
        (target, "--target"),
        (language, "--language"),
    ):
        if value is not None and not value.strip():
            raise typer.BadParameter(f"{name} cannot be empty.")
    if target is not None and engine is None:
        raise typer.BadParameter("--target requires --engine.")

    def inspect() -> AudiobookDiagnosticReport:
        backend, _ = _service()
        return audiobook_diagnostics(
            CatalogApplicationService(backend),
            ResourceApplicationService(backend),
            inventory=runtime_status(),
            engine=engine,
            target=target,
            language=language,
        )

    report = _run(inspect, debug=debug)
    if json_mode:
        _json_dump(asdict(report))
    else:
        render_audiobook_doctor(report, _output)
    if report.render_prerequisites != "ready":
        raise typer.Exit(code=1)


def _service() -> tuple[Any, AudiobookApplicationService]:
    from ..readio_backend import ReadioBackend, create_readio

    backend = ReadioBackend(create_readio())
    return backend, AudiobookApplicationService(backend)


def _is_expected_error(error: Exception) -> bool:
    return isinstance(error, (ApplicationError, ValueError, OSError, ImportError))


_WORKFLOW_FAILURE_DETAIL_LABELS = (
    ("specialist_code", "Specialist code"),
    ("specialist_error_type", "Error type"),
    ("specialist_error_message", "Specialist message"),
    ("error_engine", "Engine"),
    ("error_segment_number", "Speech"),
    ("error_segment_id", "Speech ID"),
    ("chapter_source_number", "Chapter"),
    ("chapter_id", "Chapter ID"),
    ("render_diagnostics", "Diagnostics"),
    ("error_root_cause_type", "Root cause type"),
    ("error_root_cause_message", "Root cause"),
)


def _workflow_failure_summary(
    failure: WorkflowFailureError,
) -> tuple[tuple[str, object], ...]:
    summary = []
    for key, label in _WORKFLOW_FAILURE_DETAIL_LABELS:
        value = failure.details.get(key)
        if value is not None and value != "":
            summary.append((label, value))
    return tuple(summary)


def _should_suggest_doctor(error: Exception) -> bool:
    message = str(error).casefold()
    if "ffmpeg" in message or "ffprobe" in message:
        return True
    if not isinstance(error, WorkflowFailureError):
        return False
    if error.package == "voicerender" and error.stage == "preflight":
        return True
    return error.category == "workflow preflight failure" and (
        error.package in {"voicerender", "audioexport"}
        or "engine" in message
        or "renderer" in message
    )


def _print_doctor_hint() -> None:
    typer.echo(
        "Run `ttsforge doctor` to check engine and FFmpeg prerequisites.",
        err=True,
    )


def _run(
    action: Callable[[], T],
    *,
    debug: bool,
    failure_code: int = 1,
    suggest_doctor: bool = False,
) -> T:
    try:
        return action()
    except Exception as error:
        expected: Exception = error
        if not _is_expected_error(error):
            from ..readio_backend import normalize_readio_error

            normalized = normalize_readio_error(error)
            if normalized is None:
                raise
            expected = normalized
        if debug:
            traceback.print_exception(error)
        elif isinstance(expected, WorkflowFailureError):
            typer.echo(f"Error ({expected.category}): {expected}", err=True)
            for label, value in (
                ("Stage", expected.stage),
                ("Package", expected.package),
                ("Selector", expected.selector),
                ("Code", expected.code),
            ):
                if value:
                    typer.echo(f"{label}: {value}", err=True)
            specialist_summary = _workflow_failure_summary(expected)
            for label, value in specialist_summary:
                typer.echo(f"{label}: {value}", err=True)
            specialist_labels = {label for label, _ in specialist_summary}
            presented_fields = {
                key
                for key, label in _WORKFLOW_FAILURE_DETAIL_LABELS
                if label in specialist_labels
            }
            saved_setup = expected.details.get("saved_setup")
            if isinstance(saved_setup, Mapping):
                project = saved_setup.get("project")
                intent = saved_setup.get("intent")
                profile = saved_setup.get("profile")
                if project:
                    typer.echo(
                        f"Saved setup remains available in {project}.",
                        err=True,
                    )
                if intent:
                    typer.echo(f"  Intent: {intent}", err=True)
                if profile:
                    typer.echo(f"  Profile: {profile}", err=True)
            if expected.category == "output collision":
                typer.echo(
                    "Pass --replace-output only when replacing the "
                    "existing M4B is intentional.",
                    err=True,
                )
            elif expected.category == "render-stage failure":
                typer.echo(
                    "Resolve the renderer issue, then rerun the same convert command.",
                    err=True,
                )
            elif isinstance(saved_setup, Mapping):
                typer.echo(
                    "Resolve the issue, then rerun the same convert command.",
                    err=True,
                )
            remaining_details = {
                key: value
                for key, value in expected.details.items()
                if key != "saved_setup" and key not in presented_fields
            }
            if remaining_details:
                details_json = json.dumps(
                    remaining_details,
                    ensure_ascii=False,
                    default=str,
                )
                typer.echo(f"Details: {details_json}", err=True)
            if suggest_doctor and _should_suggest_doctor(expected):
                _print_doctor_hint()
            typer.echo("Use --debug for a traceback.", err=True)
        else:
            typer.echo(f"Error: {expected}", err=True)
            code = getattr(expected, "code", None)
            if code:
                typer.echo(f"Code: {code}", err=True)
            details = getattr(expected, "details", None)
            if details:
                typer.echo(
                    json.dumps(details, ensure_ascii=False, default=str),
                    err=True,
                )
            if suggest_doctor and _should_suggest_doctor(expected):
                _print_doctor_hint()
            typer.echo("Use --debug for a traceback.", err=True)
        raise typer.Exit(code=failure_code) from error


def _json_dump(payload: object) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _display_pronunciation_result(payload: object, *, json_mode: bool) -> None:
    if json_mode:
        _json_dump(payload)
    else:
        _output.print_json(data=payload)


def _pronunciation_selection(
    lexicons: list[str] | None,
    g2lex_files: list[Path] | None,
    policy: Literal["auto", "installed-only"] | None,
    *,
    clear: bool = False,
) -> PronunciationSelection | None:
    if clear and (lexicons is not None or g2lex_files is not None):
        raise InputValidationError(
            "--clear-pronunciation cannot be combined with --lexicon or --g2lex."
        )
    if not clear and lexicons is None and g2lex_files is None and policy is None:
        return None
    if clear:
        return PronunciationSelection(
            lexicons=(), g2lex_files=(), lexicon_data_policy=policy
        )
    return PronunciationSelection(
        lexicons=None if lexicons is None else tuple(lexicons),
        g2lex_files=(
            None
            if g2lex_files is None
            else tuple(path.expanduser() for path in g2lex_files)
        ),
        lexicon_data_policy=policy,
    )


@pronunciation_app.command("list")
def pronunciation_list(
    engine: Annotated[str, typer.Option("--engine")],
    language: Annotated[str | None, typer.Option("--language")] = None,
    target: Annotated[str | None, typer.Option("--target")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    preference: Annotated[
        Literal["auto", "installed-only"], typer.Option("--preference")
    ] = "auto",
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Discover named pronunciation lexicons for an engine."""
    backend, _ = _service()
    result = _run(
        lambda: CatalogApplicationService(backend).lexicons(
            engine=engine,
            language=language,
            target=target,
            offline=offline,
            refresh=refresh,
            preference=preference,
        ),
        debug=debug,
    )
    _display_pronunciation_result(result, json_mode=json_mode)


@pronunciation_app.command("inspect")
def pronunciation_inspect(
    selector: Annotated[str, typer.Argument()],
    engine: Annotated[str, typer.Option("--engine")],
    language: Annotated[str | None, typer.Option("--language")] = None,
    target: Annotated[str | None, typer.Option("--target")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    preference: Annotated[
        Literal["auto", "installed-only"], typer.Option("--preference")
    ] = "auto",
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect one named pronunciation lexicon."""
    backend, _ = _service()
    result = _run(
        lambda: CatalogApplicationService(backend).inspect_lexicon(
            selector,
            engine=engine,
            language=language,
            target=target,
            offline=offline,
            refresh=refresh,
            preference=preference,
        ),
        debug=debug,
    )
    _display_pronunciation_result(result, json_mode=json_mode)


@pronunciation_app.command("inspect-file")
def pronunciation_inspect_file(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    engine: Annotated[str, typer.Option("--engine")],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect a local G2Lex file without copying or editing it."""
    backend, _ = _service()
    result = _run(
        lambda: CatalogApplicationService(backend).inspect_lexicon_file(
            path.expanduser(), engine=engine
        ),
        debug=debug,
    )
    _display_pronunciation_result(result, json_mode=json_mode)


@pronunciation_app.command("stack")
def pronunciation_stack(
    project: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    narration_id: Annotated[str | None, typer.Option("--narration")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect the effective pronunciation stack saved for a project narration."""

    def inspect() -> dict[str, object]:
        backend, audiobook = _service()
        paths = ProjectPaths.for_root(project.expanduser())
        if narration_id is None:
            request = audiobook.load_saved_setup(paths)
        else:
            narrations = NarrationApplicationService(
                audiobook, CatalogApplicationService(backend)
            )
            request, _ = narrations.request_for_render(paths, narration_id)
        if request is None:
            raise InputValidationError(f"No saved setup exists in {paths.root}.")
        if request.engine is None or request.target is None or request.language is None:
            raise InputValidationError(
                "A saved setup must resolve an engine, target, and language."
            )
        options = dict(request.engine_options)
        for name, value in (
            ("lexicons", request.pronunciation.lexicons),
            ("g2lex_files", request.pronunciation.g2lex_files),
            ("lexicon_data_policy", request.pronunciation.lexicon_data_policy),
        ):
            if value is not None:
                options[name] = value
        binding = {
            "renderer": request.engine,
            "target_id": request.target,
            "voice": request.voice,
            "options": options,
        }
        return CatalogApplicationService(backend).pronunciation_stack(
            binding, language=request.language
        )

    result = _run(inspect, debug=debug)
    _display_pronunciation_result(result, json_mode=json_mode)


@app.command("worker")
def worker_command(
    protocol: Annotated[
        str,
        typer.Option("--protocol", help="Worker transport protocol (jsonl)."),
    ] = "jsonl",
) -> None:
    """Run the machine-facing worker transport."""
    if protocol != "jsonl":
        raise typer.BadParameter("only the jsonl protocol is supported")
    from ..worker.application import run_application_method
    from ..worker.server import serve_jsonl_worker
    from ..worker.transport import reserve_protocol_stdout

    with reserve_protocol_stdout() as protocol_stream:
        result = serve_jsonl_worker(
            sys.stdin.buffer,
            protocol_stream,
            sys.stderr,
            workflow_runner=run_application_method,
        )
    if result != 0:
        raise typer.Exit(code=result)


@runtime_app.command("status")
def runtime_status_command(
    json_mode: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    inventory = runtime_status()
    if json_mode:
        _json_dump(inventory)
        return
    python = cast(dict[str, object], inventory["python"])
    host = cast(dict[str, object], inventory["platform"])
    _output.print(
        f"Python {python['version']} ({python['implementation']}) on "
        f"{host['os']}/{host['arch']}"
    )
    _output.print(f"Runtime fingerprint: {inventory['runtime_fingerprint']}")
    for name, tool in cast(dict[str, dict[str, object]], inventory["tools"]).items():
        status = tool.get("version") or "unavailable"
        _output.print(f"{name}: {status}")
    _output.print("Hardware and portability claims are not certified.")


@runtime_app.command("doctor")
def runtime_doctor_command(
    json_mode: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    report = runtime_doctor()
    if json_mode:
        _json_dump(report)
    else:
        _output.print(
            "Local runtime prerequisites are "
            f"{'ready' if report['ready'] else 'not ready'}."
        )
        for check in cast(list[dict[str, object]], report["checks"]):
            _output.print(f"{check['status']}: {check['message']}")
            if check["remediation"]:
                _output.print(f"  Remediation: {check['remediation']}")
    if report["ready"] is not True:
        raise typer.Exit(code=1)


@runtime_app.command("capabilities")
def runtime_capabilities_command(
    json_mode: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    try:
        _, application = _service()
        capabilities = application.capabilities()
    except (ApplicationError, ImportError, OSError) as error:
        failure = {
            "schema": "ttsforge-runtime-capabilities",
            "version": 1,
            "error": {"type": type(error).__name__, "message": str(error)},
            "hardware_support_certified": False,
        }
        if json_mode:
            _json_dump(failure)
        else:
            _output.print(f"Capability discovery failed: {error}")
        raise typer.Exit(code=1) from error
    report = {
        "schema": "ttsforge-runtime-capabilities",
        "version": 1,
        "runtime": runtime_status(),
        "audiobook": asdict(capabilities),
        "model_inventory": {
            "performed": False,
            "reason": "Capability discovery does not load or enumerate model assets.",
        },
        "hardware_support_certified": False,
    }
    if json_mode:
        _json_dump(report)
        return
    _output.print("Available audiobook capabilities:")
    for name, available in asdict(capabilities).items():
        _output.print(f"{name}: {available}")
    _output.print("Hardware support is observational and not certified.")


@runtime_app.command("verify")
def runtime_verify_command(
    lock: Annotated[Path | None, typer.Option("--lock")] = None,
    smoke_test: Annotated[bool, typer.Option("--smoke-test")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    try:
        report = verify_runtime(lock, smoke_test=smoke_test)
    except (OSError, ValueError) as error:
        failure = {
            "schema": "ttsforge-runtime-verification",
            "version": 1,
            "mode": "locked" if lock is not None else "observed-only",
            "verified": False,
            "error": {"type": type(error).__name__, "message": str(error)},
            "checks": [],
        }
        if json_mode:
            _json_dump(failure)
        else:
            _output.print(f"Runtime verification failed: {error}")
        raise typer.Exit(code=1) from error
    if json_mode:
        _json_dump(report)
    else:
        _output.print(
            f"Runtime verification {'passed' if report['verified'] else 'failed'} "
            f"({report['mode']} mode)."
        )
        for check in cast(list[dict[str, object]], report["checks"]):
            _output.print(f"{check['status']}: {check['message']}")
    if report["verified"] is not True:
        raise typer.Exit(code=1)


def _write_preview_file(path: Path, payload: bytes) -> Path:
    output = path.expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with output.open("xb") as stream:
            created = True
            stream.write(payload)
    except FileExistsError as error:
        raise OperationConflictError(
            f"Preview output already exists: {output}."
        ) from error
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise
    return output


def _parse_engine_options(values: list[str] | None) -> dict[str, object]:
    options: dict[str, object] = {}
    for value in values or ():
        key, separator, raw_value = value.partition("=")
        if not separator or not key.strip():
            raise InputValidationError(
                f"Invalid engine option {value!r}; use KEY=VALUE."
            )
        key = key.strip()
        if key in options:
            raise InputValidationError(
                f"Engine option {key!r} was provided more than once."
            )
        try:
            options[key] = json.loads(raw_value)
        except json.JSONDecodeError:
            options[key] = raw_value
    return options


def _overrides(**values: object) -> InputOverrides:
    return InputOverrides(
        frozenset(
            name
            for name, value in values.items()
            if value is not None and value is not False
        )
    )


def _narration_service() -> tuple[
    AudiobookApplicationService, NarrationApplicationService
]:
    backend, audiobook = _service()
    catalog = CatalogApplicationService(backend)
    return audiobook, NarrationApplicationService(audiobook, catalog)


def _library_service() -> LibraryApplicationService:
    backend, audiobook = _service()
    narrations = NarrationApplicationService(
        audiobook, CatalogApplicationService(backend)
    )
    return LibraryApplicationService(audiobook, narrations)


@projects_app.command("list")
def projects_list(
    root: Annotated[Path, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Discover TTSForge projects below a library directory."""
    projects = _run(lambda: _library_service().list(root), debug=debug)
    if json_mode:
        _json_dump([asdict(item) for item in projects])
        return
    if not projects:
        _output.print(f"No TTSForge projects found under {root}.")
        return
    for item in projects:
        _output.print(f"{item.title or item.project.name}: {item.project}")
        _output.print(
            f"  Chapters: {item.selected_chapter_count}/{item.chapter_count}; "
            f"narrations: {len(item.narrations)}; QC: {item.qc_state or 'unknown'}"
        )
        if item.error:
            _output.print(f"  Error: {item.error}")


@projects_app.command("info")
def projects_info(
    project: Annotated[Path, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect one TTSForge project directory."""
    summary = _run(lambda: _library_service().inspect(project), debug=debug)
    if json_mode:
        _json_dump(asdict(summary))
        return
    _output.print(f"Project: {summary.project}")
    _output.print(f"Title: {summary.title or 'not set'}")
    _output.print(f"Author: {summary.author or 'not set'}")
    _output.print(f"Source: {summary.source or 'not set'}")
    _output.print(
        f"Chapters: {summary.selected_chapter_count}/{summary.chapter_count} selected"
    )
    _output.print(f"QC: {summary.qc_state or 'unknown'}")
    for narration in summary.narrations:
        primary = " (primary)" if narration.primary else ""
        _output.print(f"Narration: {narration.display_name}{primary} [{narration.id}]")
    for output in summary.outputs:
        _output.print(f"Output: {output}")
    if summary.error:
        _output.print(f"Error: {summary.error}")


def _prepare_narration_render(
    project: Path,
    narration_id: str,
    *,
    rebuild_from: str | None = None,
    replace_output: bool = False,
) -> tuple[ConversionCoordinator, PreparedConversion]:
    backend, audiobook = _service()
    catalog = CatalogApplicationService(backend)
    narrations = NarrationApplicationService(audiobook, catalog)
    preparation = narrations.prepare_render(
        ProjectPaths.for_root(project),
        narration_id,
        rebuild_from=rebuild_from,
        replace_output=replace_output,
    )
    coordinator = ConversionCoordinator(audiobook, catalog)
    prepared = coordinator.prepare(
        preparation.request, InputOverrides(), preparation=preparation
    )
    return coordinator, prepared


@narration_app.command("list")
def narration_list(
    project: Annotated[Path, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List the primary and additional narrations in a TTSForge project."""
    _, narrations = _narration_service()
    values = _run(lambda: narrations.list(ProjectPaths.for_root(project)), debug=debug)
    if json_mode:
        _json_dump(values)
    elif not values:
        _output.print("No narrations configured.")
    else:
        for item in values:
            primary = " (primary)" if item.primary else ""
            _output.print(f"{item.display_name}{primary} [{item.id}]")
            if item.error:
                _output.print(f"  Error: {item.error}")


@narration_app.command("info")
def narration_info(
    project: Annotated[Path, typer.Argument()],
    narration_id: Annotated[str, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Show the saved configuration summary for one narration."""
    _, narrations = _narration_service()
    item = _run(
        lambda: narrations.get(ProjectPaths.for_root(project), narration_id),
        debug=debug,
    )
    if json_mode:
        _json_dump(item)
    else:
        _output.print(f"{item.display_name} [{item.id}]")
        _output.print(f"Primary: {'yes' if item.primary else 'no'}")
        _output.print(f"Output: {item.output or 'not configured'}")
        _output.print(f"Engine: {item.engine or 'not configured'}")
        _output.print(f"Target: {item.target or 'not configured'}")
        _output.print(f"Voice: {item.voice or 'default'}")
        if item.error:
            _output.print(f"Error: {item.error}")


@narration_app.command("create")
def narration_create(
    project: Annotated[Path, typer.Argument()],
    display_name: Annotated[str, typer.Option("--name")],
    engine: Annotated[str, typer.Option("--engine")],
    target: Annotated[str, typer.Option("--target")],
    voice: Annotated[str | None, typer.Option("--voice")] = None,
    engine_option: Annotated[list[str] | None, typer.Option("--engine-option")] = None,
    lexicon: Annotated[list[str] | None, typer.Option("--lexicon")] = None,
    g2lex: Annotated[list[Path] | None, typer.Option("--g2lex")] = None,
    lexicon_data_policy: Annotated[
        Literal["auto", "installed-only"] | None, typer.Option("--lexicon-data-policy")
    ] = None,
    clear_pronunciation: Annotated[bool, typer.Option("--clear-pronunciation")] = False,
    speed: Annotated[float | None, typer.Option("--speed")] = None,
    output: Annotated[Path | None, typer.Option("--output")] = None,
    baseline_id: Annotated[str | None, typer.Option("--baseline")] = None,
    speech_profile: Annotated[Path | None, typer.Option("--speech-profile")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Create and persist an additional narration without rendering it."""
    _, narrations = _narration_service()
    item = _run(
        lambda: narrations.create(
            ProjectPaths.for_root(project),
            display_name=display_name,
            engine=engine,
            target=target,
            voice=voice,
            engine_options=_parse_engine_options(engine_option),
            pronunciation=_pronunciation_selection(
                lexicon, g2lex, lexicon_data_policy, clear=clear_pronunciation
            ),
            speed=speed,
            output=output,
            baseline_id=baseline_id,
            speech_profile=speech_profile,
        ),
        debug=debug,
    )
    if json_mode:
        _json_dump(item)
    else:
        _output.print(f"Created narration {item.display_name} [{item.id}].")
        _output.print(f"Output: {item.output}")


@narration_app.command("preflight")
def narration_preflight(
    project: Annotated[Path, typer.Argument()],
    narration_id: Annotated[str, typer.Argument()],
    rebuild_from: Annotated[str | None, typer.Option("--rebuild-from")] = None,
    replace_output: Annotated[bool, typer.Option("--replace-output")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect the Readio workflow for a saved narration."""
    _validate_rebuild_stage(rebuild_from)
    _, prepared = _run(
        lambda: _prepare_narration_render(
            project,
            narration_id,
            rebuild_from=rebuild_from,
            replace_output=replace_output,
        ),
        debug=debug,
    )
    if json_mode:
        _json_dump(prepared.preflight)
    else:
        render_preflight(prepared.preflight, _output, spacy_model=prepared.spacy_model)


@narration_app.command("render")
def narration_render(
    project: Annotated[Path, typer.Argument()],
    narration_id: Annotated[str, typer.Argument()],
    rebuild_from: Annotated[str | None, typer.Option("--rebuild-from")] = None,
    replace_output: Annotated[bool, typer.Option("--replace-output")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Resume or explicitly rebuild the saved narration workflow."""
    _validate_rebuild_stage(rebuild_from)
    coordinator, prepared = _run(
        lambda: _prepare_narration_render(
            project,
            narration_id,
            rebuild_from=rebuild_from,
            replace_output=replace_output,
        ),
        debug=debug,
    )
    result = _run(lambda: coordinator.execute(prepared), debug=debug)
    if json_mode:
        _json_dump(
            {
                "narration_id": narration_id,
                "rebuild_from": rebuild_from,
                "workflow": _workflow_payload(prepared.preflight.workflow),
                "result": asdict(result),
            }
        )
    else:
        render_completion(
            result,
            _output,
            configuration_variant=prepared.preparation.paths.variant_key,
            retention_policy=prepared.preflight.setup.request.retention_policy,
        )


@narration_app.command("delete")
def narration_delete(
    project: Annotated[Path, typer.Argument()],
    narration_id: Annotated[str, typer.Argument()],
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Delete an additional narration setup without deleting rendered audio."""
    _, narrations = _narration_service()
    _run(
        lambda: narrations.delete(ProjectPaths.for_root(project), narration_id),
        debug=debug,
    )
    _output.print(f"Deleted narration {narration_id}. Rendered audio was kept.")


def _choose_catalog_value(
    label: str,
    items: tuple[CatalogChoiceView, ...],
    *,
    optional: bool = False,
) -> str | None:
    render_catalog(label, items, _output)
    identifiers = tuple(item.id for item in items)
    if not identifiers:
        prompt = f"{label} ID (blank for engine default)" if optional else f"{label} ID"
        value = (
            cast(str, typer.prompt(prompt, default=""))
            if optional
            else cast(str, typer.prompt(prompt))
        )
        return (value or None) if optional else value

    default = "" if optional else (identifiers[0] if len(identifiers) == 1 else "")
    value = cast(
        str,
        typer.prompt(
            f"{label} ID (number or identifier)",
            default=default,
        ),
    )
    if not value and optional:
        return None
    if value.isdecimal():
        row = int(value)
        if 1 <= row <= len(identifiers):
            return identifiers[row - 1]
    if value in identifiers:
        return value
    raise typer.BadParameter(f"Unknown {label.lower()} selection: {value!r}.")


def _reject_reference_only_target(
    target: str,
    choices: tuple[TargetChoiceView, ...],
) -> None:
    if any(choice.id == target and choice.reference_only for choice in choices):
        raise InputValidationError(
            f"Target {target!r} requires reference audio, "
            "which TTSForge does not support."
        )


def _prompt_choice(label: str, choices: tuple[str, ...], default: str) -> str:
    value = cast(str, typer.prompt(label, default=default))
    if value.isdecimal():
        row = int(value)
        if 1 <= row <= len(choices):
            return choices[row - 1]
    if value in choices:
        return value
    available = ", ".join(choices)
    raise InputValidationError(f"Choose {label.lower()} from: {available}.")


def _choose_spacy_tier(default: str | None, models: tuple[SpacyModelView, ...]) -> str:
    installed_tiers = {item.tier for item in models if item.installed}
    _output.print("spaCy model")
    for index, tier in enumerate(_SPACY_CHOICES, 1):
        marker = (
            " [installed]"
            if tier in installed_tiers and tier in {"sm", "md", "lg", "trf"}
            else ""
        )
        _output.print(f"  {index}. {tier:<4} {_SPACY_LABELS[tier]}{marker}")
    return _prompt_choice("spaCy model", _SPACY_CHOICES, default or "sm")


def _choose_pause_timing(default: str | None) -> str:
    return _prompt_choice(
        "Pause timing (fixed/natural/engaging)",
        _PAUSE_TIMING_CHOICES,
        default or "engaging",
    )


def _prompt_speech_profile(
    default: Path | None,
    *,
    directory: Path,
) -> Path | None:
    detected = discover_speech_replacement_profiles(directory)
    entries: list[tuple[str, Path | None]] = [("none", None)]

    if default is not None and default not in detected:
        entries.append((f"{default}  [current]", default))

    for path in detected:
        marker = "  [current]" if default == path else "  [detected]"
        entries.append((f"{path.name}{marker}", path))

    custom_index = len(entries) + 1
    _output.print("Speech replacement profile")
    for index, (label, _) in enumerate(entries, 1):
        _output.print(f"  {index}. {label}")
    _output.print(f"  {custom_index}. enter custom path...")

    default_index = 1
    if default is not None:
        for index, (_, candidate) in enumerate(entries, 1):
            if candidate == default:
                default_index = index
                break

    selection = cast(
        str,
        typer.prompt("Speech replacement profile", default=str(default_index)),
    )
    if selection.isdecimal():
        selected = int(selection)
        if 1 <= selected <= len(entries):
            return entries[selected - 1][1]
        if selected == custom_index:
            custom = cast(
                str,
                typer.prompt("Speech replacement profile path", default=""),
            )
            return Path(custom).expanduser() if custom else None
        raise InputValidationError(
            f"Choose speech replacement profile from 1 to {custom_index}."
        )

    if selection.casefold() == "none":
        return None
    return Path(selection).expanduser() if selection else None


def _retention_label(policy: RetentionPolicy) -> str:
    return {
        "final": "Final audiobook only",
        "rendered": "Keep rendered speech",
        "all": "Keep all audio",
    }[policy]


def _prompt_audio_retention(default: RetentionPolicy) -> RetentionPolicy:
    _output.print("Audio retention after successful export")
    _output.print("  1. Final audiobook only, remove generated intermediate audio")
    _output.print("  2. Keep rendered speech, remove composed intermediate audio")
    _output.print("  3. Keep all audio")
    _output.print(
        "Changing this later will not restore removed audio; "
        "future edits may require synthesis again."
    )
    choices: dict[str, RetentionPolicy] = {
        "1": "final",
        "2": "rendered",
        "3": "all",
    }
    default_choice = {policy: choice for choice, policy in choices.items()}[default]
    while True:
        try:
            choice = typer.prompt("Audio retention", default=default_choice).strip()
        except EOFError as error:
            _output.print("Audio retention selection aborted.")
            raise typer.Abort() from error
        selected = choices.get(choice)
        if selected is not None:
            return selected
        _output.print("Choose 1, 2, or 3.")


def _confirm_language(language: str | None, preparation: SetupPreparation) -> str:
    if preparation.origins.should_confirm_derived("language"):
        if language is None:
            return cast(str, typer.prompt("Language"))
        return cast(str, typer.prompt("Language", default=language))
    if language is None:
        return cast(str, typer.prompt("Language"))
    return language


def _complete_interactive_setup(
    backend: Any,
    preparation: SetupPreparation,
) -> AudiobookRequest:
    request = preparation.request
    chapters = request.chapters
    language = request.language
    engine = request.engine
    target = request.target
    voice = request.voice
    engine_options = request.engine_options
    speed = request.speed
    spacy = request.spacy
    speech_profile = request.speech_profile
    pause_timing = request.pause_timing

    if preparation.origins.should_confirm_derived("chapters"):
        chapters = choose_chapters(
            preparation.inspection,
            _output,
            default=chapters or "all",
        )
    language = _confirm_language(language, preparation)
    if preparation.origins.needs_input("spacy"):
        models = backend.list_spacy_models(language)
        spacy = _choose_spacy_tier(spacy, models)

    language_changed = language != request.language
    explicit = preparation.origins.explicit
    if language_changed:
        if "engine" not in explicit:
            engine = None
        if "target" not in explicit:
            target = None
        if "voice" not in explicit:
            voice = None
        if "engine_options" not in explicit:
            engine_options = {}
        if "speed" not in explicit:
            speed = None

    if engine is None:
        engine = _choose_catalog_value(
            f"Engines for {language}",
            tuple(engine_choice_view(item) for item in backend.list_engines()),
        )
    if engine is None:
        raise InputValidationError("An engine must be selected.")

    target_views = tuple(
        target_choice_view(item)
        for item in backend.list_targets(
            engine=engine,
            language=language,
            offline=request.offline,
            refresh=request.refresh,
        )
    )
    if target is not None:
        _reject_reference_only_target(target, target_views)
        if (
            language_changed
            and "target" in explicit
            and not any(choice.id == target for choice in target_views)
        ):
            raise InputValidationError(
                f"Target {target!r} is not available for language {language!r}."
            )
    else:
        selectable_targets = tuple(
            choice for choice in target_views if not choice.reference_only
        )
        if not selectable_targets and target_views:
            raise InputValidationError(
                "No supported audiobook targets are available. "
                "Reference-audio enrollment is not supported by TTSForge."
            )
        target = _choose_catalog_value(
            f"{engine.capitalize()} targets for {language}",
            selectable_targets,
        )
    if target is None:
        raise InputValidationError("A render target must be selected.")

    def discover_voices() -> tuple[VoiceChoiceView, ...]:
        return tuple(
            voice_choice_view(voice)
            for voice in backend.list_voices(
                engine=engine,
                target=target,
                language=language,
                offline=request.offline,
                refresh=request.refresh,
            )
        )

    if language_changed and voice is not None and "voice" in explicit:
        available_voices = discover_voices()
        if not any(choice.id == voice for choice in available_voices):
            raise InputValidationError(
                f"Voice {voice!r} is not available for language {language!r}."
            )
    if voice is None and (
        preparation.origins.needs_input("voice")
        or (language_changed and "voice" not in explicit)
    ):
        voice = _choose_catalog_value(
            f"Voices for {language} / {target}",
            discover_voices(),
            optional=True,
        )
    if preparation.origins.needs_input("speech_profile"):
        speech_profile = _prompt_speech_profile(
            speech_profile,
            directory=request.source.parent,
        )
    if preparation.origins.needs_input("pause_timing"):
        pause_timing = _choose_pause_timing(pause_timing)

    return replace(
        request,
        chapters=chapters,
        language=language,
        engine=engine,
        target=target,
        voice=voice,
        engine_options=engine_options,
        speed=speed,
        spacy=spacy,
        speech_profile=speech_profile,
        pause_timing=pause_timing,
    )


def _confirm_spacy_model(
    model: SpacyModelView,
    *,
    json_mode: bool,
    interactive: bool,
    confirm: bool,
    offline: bool,
    assume_yes: bool,
) -> bool:
    if not json_mode:
        _output.print("spaCy")
        _output.print(f"  Model  {model.model}")
        status = "installed"
        if model.model_version:
            status += f" {model.model_version}"
        if not model.installed:
            status = "not installed"
        _output.print(f"  Status {status}")
    if model.installed or offline:
        return True
    if confirm and not typer.confirm(f"Download {model.model}?", default=True):
        return False
    if not interactive and not assume_yes:
        raise InputValidationError(
            f"spaCy model {model.model!r} is missing. "
            "Run interactively or pass --yes to download it."
        )
    if not json_mode:
        _output.print(f"Installing {model.model}...")
    return True


def _inspection_payload(inspection: BookInspectionView) -> dict[str, object]:
    return {
        "source": str(inspection.source),
        "kind": inspection.kind,
        "title": inspection.title,
        "author": inspection.author,
        "language": inspection.language,
        "chapters": [asdict(chapter) for chapter in inspection.chapters],
        "cover": str(inspection.cover) if inspection.cover is not None else None,
        "metadata": asdict(inspection.metadata),
    }


def _workflow_payload(plan: WorkflowPlanView) -> dict[str, object]:
    return asdict(plan)


@app.command()
def preview(
    project: Annotated[Path, typer.Argument()],
    text: Annotated[str, typer.Option("--text")],
    output: Annotated[Path, typer.Option("--output")],
    narration_id: Annotated[str | None, typer.Option("--narration")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Synthesize explicit text with a saved narration and write a WAV preview."""
    backend, audiobook = _service()
    catalog = CatalogApplicationService(backend)
    narrations = NarrationApplicationService(audiobook, catalog)
    previews = PreviewApplicationService(narrations, backend)
    request = PreviewRequest(
        project=project,
        narration_id=narration_id,
        text=text,
    )
    cancellation = previews.new_cancellation_token()

    def generate() -> tuple[object, Path]:
        previous_handler = signal.getsignal(signal.SIGINT)

        def cancel(_signum: int, _frame: object) -> None:
            cancellation.cancel()

        signal.signal(signal.SIGINT, cancel)
        try:
            result = previews.preview(request, cancellation=cancellation)
            output_path = _write_preview_file(output, result.audio.wav)
            return result, output_path
        finally:
            signal.signal(signal.SIGINT, previous_handler)

    result, output_path = _run(generate, debug=debug)
    if json_mode:
        _json_dump(
            {
                "narration_id": result.narration_id,
                "excerpt": result.excerpt,
                "audio": {
                    "sample_rate": result.audio.sample_rate,
                    "channels": result.audio.channels,
                    "frames": result.audio.frames,
                    "duration_seconds": result.audio.duration_seconds,
                    "warnings": result.audio.warnings,
                },
                "output": output_path,
            }
        )
    else:
        _output.print(
            f"Wrote preview WAV {output_path} "
            f"({result.audio.duration_seconds:.1f}s, {result.audio.sample_rate} Hz)."
        )


def _render_existing_narrations(views: tuple[NarrationView, ...]) -> None:
    table = Table("ID", "Engine", "Voice", "State", "Output")
    for item in views:
        table.add_row(
            item.id,
            item.engine or "not set",
            item.voice or "default",
            item.state,
            str(item.output) if item.output is not None else "not set",
        )
    _output.print(table)


def _prompt_narration_id(
    views: tuple[NarrationView, ...], *, label: str, default_id: str | None = None
) -> NarrationView | None:
    _render_existing_narrations(views)
    default = default_id or ""
    value = cast(
        str,
        typer.prompt(f"{label} (number or ID, 0 to cancel)", default=default),
    )
    if value == "0":
        return None
    if value.isdecimal():
        index = int(value)
        if 1 <= index <= len(views):
            return views[index - 1]
    for item in views:
        if item.id == value:
            return item
    raise InputValidationError(f"Unknown narration selection: {value!r}.")


def _prompt_existing_project_action(views: tuple[NarrationView, ...]) -> str:
    _render_existing_narrations(views)
    _output.print("1. Create a new audiobook variant")
    _output.print("2. Resume an existing narration")
    _output.print("0. Cancel")
    has_complete = any(item.state == "complete" for item in views)
    default = "1" if has_complete else "2"
    choice = cast(str, typer.prompt("Choice", default=default))
    if choice in {"1", "new"}:
        return "new"
    if choice in {"2", "resume"}:
        return "resume"
    if choice in {"0", "cancel"}:
        return "cancel"
    raise InputValidationError("Choose 1 to create, 2 to resume, or 0 to cancel.")


def _matches_narration_overrides(
    request: AudiobookRequest,
    saved: AudiobookRequest,
    overrides: InputOverrides,
) -> bool:
    fields = (
        "chapters",
        "language",
        "spacy",
        "speech_profile",
        "pause_timing",
        "engine",
        "target",
        "voice",
        "engine_options",
        "pronunciation",
        "speed",
    )
    return all(
        not overrides.includes(field_name)
        or getattr(request, field_name) == getattr(saved, field_name)
        for field_name in fields
    )


ConvertNarrationSelection = tuple[
    AudiobookRequest,
    InputOverrides,
    str | None,
    str | None,
    NarrationView | None,
    bool,
]


def _select_existing_narration(
    narrations: NarrationApplicationService,
    paths: ProjectPaths,
    request: AudiobookRequest,
    overrides: InputOverrides,
    selected: NarrationView,
    *,
    debug: bool,
) -> ConvertNarrationSelection:
    if selected.error is not None:
        raise OperationConflictError(
            f"Narration {selected.id!r} is not safe to resume: {selected.error}"
        )
    if (
        selected.state == "complete"
        and selected.output is not None
        and selected.output.is_file()
        and request.rebuild_from is None
    ):
        return request, overrides, None, selected.id, selected, False
    saved_request, saved_overrides = _run(
        lambda: narrations.request_for_render(paths, selected.id), debug=debug
    )
    saved_request = replace(
        saved_request,
        rebuild_from=request.rebuild_from or saved_request.rebuild_from,
        replace_output=request.replace_output or saved_request.replace_output,
    )
    baseline_id = None if selected.primary else selected.id
    return (
        saved_request,
        saved_overrides,
        baseline_id,
        selected.id,
        None,
        False,
    )


def _infer_matching_baseline(
    narrations: NarrationApplicationService,
    paths: ProjectPaths,
    views: tuple[NarrationView, ...],
    request: AudiobookRequest,
    overrides: InputOverrides,
    *,
    debug: bool,
) -> str | None:
    def load_request(identifier: str) -> AudiobookRequest:
        saved_request, _ = _run(
            lambda: narrations.request_for_render(paths, identifier), debug=debug
        )
        return saved_request

    matching_variants: list[str] = []
    primary_matches = False
    for item in views:
        if item.error is not None:
            continue
        saved_request = load_request(item.id)
        if not _matches_narration_overrides(request, saved_request, overrides):
            continue
        if item.primary:
            primary_matches = True
        else:
            matching_variants.append(item.id)
    if len(matching_variants) == 1:
        return matching_variants[0]
    if not matching_variants and primary_matches:
        return "primary"
    return None


def _select_new_variant_baseline(
    narrations: NarrationApplicationService,
    paths: ProjectPaths,
    views: tuple[NarrationView, ...],
    request: AudiobookRequest,
    overrides: InputOverrides,
    interaction: InteractionMode,
    baseline_id: str | None,
    *,
    debug: bool,
) -> tuple[str | None, bool]:
    identifiers = {item.id for item in views}
    if baseline_id is not None and baseline_id not in identifiers:
        choices = ", ".join(sorted(identifiers)) or "none"
        raise InputValidationError(
            f"Baseline narration {baseline_id!r} is unavailable. Available: {choices}."
        )
    if baseline_id is None and len(views) > 1 and overrides.fields:
        baseline_id = _infer_matching_baseline(
            narrations, paths, views, request, overrides, debug=debug
        )
    if baseline_id is None and len(views) == 1:
        return views[0].id, False
    if baseline_id is not None or len(views) <= 1:
        return baseline_id, False
    if not interaction.interactive:
        choices = ", ".join(item.id for item in views)
        raise InputValidationError(
            "--new-variant with multiple narrations requires --baseline from: "
            f"{choices}."
        )
    selected = _prompt_narration_id(views, label="Baseline narration")
    if selected is None:
        return None, True
    return selected.id, False


def _select_convert_narration(
    source: Path,
    project: Path | None,
    interaction: InteractionMode,
    request: AudiobookRequest,
    overrides: InputOverrides,
    *,
    variant_id: str | None,
    new_variant: bool,
    baseline_id: str | None,
    debug: bool,
) -> ConvertNarrationSelection:
    if request.fresh:
        return request, overrides, None, None, None, False
    paths = ProjectPaths.for_source(source, project)
    _, narrations = _narration_service()
    views = (
        _run(lambda: narrations.list(paths), debug=debug) if paths.root.is_dir() else ()
    )
    if variant_id is not None:
        if overrides.fields:
            raise InputValidationError(
                "--variant cannot be combined with configuration options. "
                "Use --new-variant to change narration settings."
            )
        variant_view = _run(lambda: narrations.get(paths, variant_id), debug=debug)
        return _select_existing_narration(
            narrations, paths, request, overrides, variant_view, debug=debug
        )
    if new_variant:
        selected_baseline, cancelled = _select_new_variant_baseline(
            narrations,
            paths,
            views,
            request,
            overrides,
            interaction,
            baseline_id,
            debug=debug,
        )
        if cancelled:
            return request, overrides, None, None, None, True
        return (
            replace(request, new_variant=True),
            overrides,
            selected_baseline,
            None,
            None,
            False,
        )
    if interaction.interactive and views:
        action = _prompt_existing_project_action(views)
        if action == "cancel":
            return request, overrides, None, None, None, True
        if action == "new":
            baseline_view = (
                views[0]
                if len(views) == 1
                else _prompt_narration_id(views, label="Baseline narration")
            )
            if baseline_view is None:
                return request, overrides, None, None, None, True
            return (
                replace(request, new_variant=True),
                overrides,
                baseline_view.id,
                None,
                None,
                False,
            )
        resumable = [item for item in views if item.state != "complete"]
        default_id = resumable[0].id if len(resumable) == 1 else None
        resume_view = _prompt_narration_id(
            views, label="Narration to resume", default_id=default_id
        )
        if resume_view is None:
            return request, overrides, None, None, None, True
        return _select_existing_narration(
            narrations, paths, request, overrides, resume_view, debug=debug
        )
    if not interaction.interactive and (
        len(views) > 1 or (views and not views[0].primary)
    ):
        raise InputValidationError(
            "Existing narrations are ambiguous in non-interactive mode. "
            "Use --variant <id> to resume or --new-variant --baseline <id> to create."
        )
    return request, overrides, None, None, None, False


def _validate_rebuild_stage(rebuild_from: str | None) -> None:
    if rebuild_from is not None and rebuild_from not in _REBUILD_STAGES:
        choices = ", ".join(_REBUILD_STAGES)
        raise typer.BadParameter(f"Choose --rebuild-from from: {choices}.")


def _validate_convert_options(
    *,
    variant_id: str | None,
    baseline_id: str | None,
    new_variant: bool,
    fresh: bool,
    rebuild_from: str | None,
) -> None:
    if variant_id is not None and (new_variant or baseline_id is not None):
        raise typer.BadParameter(
            "--variant cannot be combined with --new-variant or --baseline."
        )
    if baseline_id is not None and not new_variant:
        raise typer.BadParameter("--baseline requires --new-variant.")
    if new_variant and fresh:
        raise typer.BadParameter("--new-variant cannot be combined with --fresh.")
    if new_variant and rebuild_from in {"convert", "compile"}:
        raise typer.BadParameter(
            "--new-variant cannot be combined with --rebuild-from convert or compile."
        )
    _validate_rebuild_stage(rebuild_from)


def _finish_convert_selection(
    cancelled: bool,
    completed_variant: NarrationView | None,
    *,
    json_mode: bool,
) -> bool:
    if cancelled:
        _output.print("Cancelled. No changes were made.")
        return True
    if completed_variant is None:
        return False
    if json_mode:
        _json_dump(
            {
                "narration_id": completed_variant.id,
                "already_complete": True,
                "output": completed_variant.output,
                "rendered": False,
            }
        )
    else:
        _output.print(
            f"{completed_variant.display_name} is already complete: "
            f"{completed_variant.output}"
        )
    return True


def _confirm_convert_setup(
    interaction: InteractionMode,
    *,
    is_new_variant_action: bool,
    selected_variant_id: str | None,
    created_variant_id: str | None,
    setup_service: NarrationApplicationService | None,
    project_root: Path,
    baseline_id: str | None,
    output: Path | None,
    retention_policy: RetentionPolicy,
) -> bool:
    if interaction.interactive and is_new_variant_action:
        _output.print(f"Based on narration: {baseline_id or 'primary'}")
        _output.print(f"Output: {output or 'not configured'}")
        _output.print(f"Intermediate audio retention: {retention_policy}")
    confirmation = (
        "Create this audiobook variant?"
        if is_new_variant_action
        else "Render this audiobook?"
        if selected_variant_id is not None
        else "Create this audiobook?"
    )
    if not interaction.confirm or typer.confirm(confirmation, default=True):
        return True
    if created_variant_id is not None:
        if setup_service is None:
            raise OperationConflictError(
                "Cannot remove the unrendered narration draft."
            )
        setup_service.delete(ProjectPaths.for_root(project_root), created_variant_id)
        _output.print("Cancelled. The unrendered narration draft was removed.")
    else:
        _output.print("Cancelled. The saved setup is ready to retry.")
    return False


@app.command()
def convert(
    source: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    project: Annotated[Path | None, typer.Option("--project")] = None,
    chapters: Annotated[str | None, typer.Option("--chapters")] = None,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    language: Annotated[str | None, typer.Option("--language")] = None,
    engine: Annotated[str | None, typer.Option("--engine")] = None,
    target: Annotated[str | None, typer.Option("--target")] = None,
    voice: Annotated[str | None, typer.Option("--voice")] = None,
    engine_option: Annotated[
        list[str] | None,
        typer.Option(
            "--engine-option",
            help="Engine-specific KEY=VALUE option; repeatable.",
        ),
    ] = None,
    lexicon: Annotated[
        list[str] | None,
        typer.Option("--lexicon", help="Named lexicon; repeat in selection order."),
    ] = None,
    g2lex: Annotated[
        list[Path] | None,
        typer.Option("--g2lex", help="Local G2Lex file; repeat in selection order."),
    ] = None,
    lexicon_data_policy: Annotated[
        Literal["auto", "installed-only"] | None, typer.Option("--lexicon-data-policy")
    ] = None,
    clear_pronunciation: Annotated[bool, typer.Option("--clear-pronunciation")] = False,
    speed: Annotated[float | None, typer.Option("--speed", min=0.5, max=2.0)] = None,
    spacy: Annotated[
        Literal["off", "auto", "sm", "md", "lg", "trf"] | None,
        typer.Option("--spacy", help="spaCy model tier."),
    ] = None,
    speech_profile: Annotated[
        Path | None,
        typer.Option("--speech-profile"),
    ] = None,
    pause_timing: Annotated[
        Literal["fixed", "natural", "engaging"] | None,
        typer.Option("--pause-timing"),
    ] = None,
    bitrate: Annotated[str | None, typer.Option("--bitrate")] = None,
    target_lufs: Annotated[float | None, typer.Option("--target-lufs")] = None,
    keep_audio: Annotated[
        RetentionPolicy | None,
        typer.Option(
            "--keep-audio",
            help="Audio retained after verified export: final, rendered, or all.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Resolve setup and retention policy without rendering or cleanup.",
        ),
    ] = False,
    title: Annotated[str | None, typer.Option("--title")] = None,
    author: Annotated[str | None, typer.Option("--author")] = None,
    cover: Annotated[
        Path | None,
        typer.Option("--cover", exists=True, dir_okay=False, readable=True),
    ] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    rebuild_from: Annotated[
        str | None,
        typer.Option(
            "--rebuild-from",
            help=(
                "Explicitly rebuild from convert, compile, render_plan, render, "
                "compose, or export."
            ),
        ),
    ] = None,
    replace_output: Annotated[
        bool,
        typer.Option(
            "--replace-output", help="Allow replacing an existing M4B output."
        ),
    ] = False,
    fresh: Annotated[
        bool,
        typer.Option("--fresh", help="Use a separate new TTSForge project directory."),
    ] = False,
    new_variant: Annotated[
        bool,
        typer.Option(
            "--new-variant",
            help=(
                "Deprecated compatibility adapter. Prefer `ttsforge narration create` "
                "and `ttsforge narration render`."
            ),
        ),
    ] = False,
    variant_id: Annotated[str | None, typer.Option("--variant")] = None,
    baseline_id: Annotated[str | None, typer.Option("--baseline")] = None,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
    non_interactive: Annotated[
        bool,
        typer.Option(
            "--non-interactive",
            help="Disable prompts; new variants require explicit engine and target.",
        ),
    ] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect, configure, and render an EPUB audiobook as M4B."""
    if new_variant and not json_mode:
        typer.echo(
            "Warning: --new-variant is deprecated. Use `ttsforge narration create` "
            "and `ttsforge narration render`.",
            err=True,
        )
    _validate_convert_options(
        variant_id=variant_id,
        baseline_id=baseline_id,
        new_variant=new_variant,
        fresh=fresh,
        rebuild_from=rebuild_from,
    )
    interaction = resolve_interaction_mode(
        json_mode=json_mode,
        assume_yes=yes,
        force_non_interactive=non_interactive,
    )
    options = _parse_engine_options(engine_option)
    pronunciation = _run(
        lambda: _pronunciation_selection(
            lexicon, g2lex, lexicon_data_policy, clear=clear_pronunciation
        ),
        debug=debug,
    )
    request = AudiobookRequest(
        source=source,
        project=project,
        chapters=chapters,
        output=output,
        language=language,
        engine=engine,
        target=target,
        voice=voice,
        engine_options=options,
        pronunciation=pronunciation or PronunciationSelection(),
        speed=speed,
        spacy=spacy,
        speech_profile=speech_profile,
        pause_timing=pause_timing,
        bitrate=bitrate,
        target_lufs=target_lufs,
        title=title,
        author=author,
        cover=cover,
        offline=offline,
        refresh=refresh,
        rebuild_from=rebuild_from,
        replace_output=replace_output,
        fresh=fresh,
        new_variant=new_variant,
        retention_policy=keep_audio or "all",
    )
    overrides = _overrides(
        chapters=chapters,
        output=output,
        language=language,
        engine=engine,
        target=target,
        voice=voice,
        engine_options=options if engine_option else None,
        speed=speed,
        pronunciation=pronunciation,
        spacy=spacy,
        speech_profile=speech_profile,
        pause_timing=pause_timing,
        bitrate=bitrate,
        target_lufs=target_lufs,
        title=title,
        author=author,
        cover=cover,
    )

    (
        request,
        overrides,
        selected_baseline_id,
        selected_variant_id,
        completed_variant,
        cancelled,
    ) = _select_convert_narration(
        source,
        project,
        interaction,
        request,
        overrides,
        variant_id=variant_id,
        new_variant=new_variant,
        baseline_id=baseline_id,
        debug=debug,
    )
    if _finish_convert_selection(cancelled, completed_variant, json_mode=json_mode):
        return

    def action() -> tuple[
        SetupPreparation,
        PreflightView | None,
        ConversionResultView | None,
        SpacyModelView | None,
        float | None,
    ]:
        backend, service = _service()
        catalog = CatalogApplicationService(backend)
        coordinator = ConversionCoordinator(service, catalog)
        if request.new_variant:
            setup_service = NarrationApplicationService(service, catalog)
            project_paths = ProjectPaths.for_source(source, project)
            existing_variant_ids = {
                item.id for item in setup_service.list(project_paths)
            }
            preparation = setup_service.prepare_setup(
                request,
                overrides,
                interactive=interaction.interactive and selected_variant_id is None,
                baseline_id=selected_baseline_id,
            )
        else:
            existing_variant_ids = set()
            preparation = service.prepare_setup(
                request,
                overrides,
                interactive=interaction.interactive and selected_variant_id is None,
            )
        if preparation.inspection.kind != "book":
            raise InputValidationError(
                "Convert requires a book source such as an EPUB."
            )
        saved_retention = load_retention_preference(preparation.paths.root)
        if interaction.interactive:
            default_retention = (
                keep_audio
                or saved_retention
                or ("all" if preparation.paths.root.exists() else "final")
            )
            retention_policy = _prompt_audio_retention(default_retention)
        else:
            retention_policy = keep_audio or saved_retention or "all"
        preparation = replace(
            preparation,
            request=replace(preparation.request, retention_policy=retention_policy),
        )
        if dry_run:
            if interaction.json:
                _json_dump(
                    {
                        "dry_run": True,
                        "project": str(preparation.paths.root),
                        "retention_policy": retention_policy,
                        "cleanup_estimate_bytes": None,
                        "cleanup_estimate_reason": (
                            "No verified output or storage inventory was checked."
                        ),
                    }
                )
            else:
                render_dry_run_summary(retention_policy, _output)
            return preparation, None, None, None, None
        if interaction.interactive and selected_variant_id is None:
            selected = _complete_interactive_setup(backend, preparation)
        else:
            selected = preparation.request
        selected = replace(selected, retention_policy=retention_policy)

        spacy_was_missing = False

        def confirm_spacy(model: SpacyModelView) -> bool:
            nonlocal spacy_was_missing
            spacy_was_missing = not model.installed
            return _confirm_spacy_model(
                model,
                json_mode=interaction.json,
                interactive=interaction.interactive,
                confirm=interaction.confirm,
                offline=selected.offline,
                assume_yes=yes,
            )

        def present_preflight(
            preflight: PreflightView, spacy_model: SpacyModelView | None
        ) -> None:
            if not interaction.json:
                render_preflight(preflight, _output, spacy_model=spacy_model)

        prepared = coordinator.prepare(
            selected,
            overrides,
            preparation=preparation,
            on_spacy_model=confirm_spacy,
            on_preflight=present_preflight,
        )
        preparation = prepared.preparation
        resolved = prepared.resolved
        spacy_model = prepared.spacy_model
        if spacy_was_missing and spacy_model is not None and not interaction.json:
            version = (
                f" {spacy_model.model_version}" if spacy_model.model_version else ""
            )
            _output.print(f"Installed {spacy_model.model}{version}")
        preflight = prepared.preflight
        is_new_variant_action = request.new_variant and selected_variant_id is None
        variant_key = resolved.preparation.paths.variant_key
        created_variant_id = (
            variant_key
            if is_new_variant_action
            and variant_key is not None
            and variant_key not in existing_variant_ids
            else None
        )
        if not _confirm_convert_setup(
            interaction,
            is_new_variant_action=is_new_variant_action,
            selected_variant_id=selected_variant_id,
            created_variant_id=created_variant_id,
            setup_service=setup_service if request.new_variant else None,
            project_root=preparation.paths.root,
            baseline_id=selected_baseline_id,
            output=resolved.request.output,
            retention_policy=retention_policy,
        ):
            return preparation, preflight, None, spacy_model, None
        if (interaction.interactive and (interaction.confirm or yes)) or (
            not interaction.interactive and keep_audio is not None
        ):
            save_retention_preference(preparation.paths.root, retention_policy)
        progress = (
            NullReadioProgress()
            if interaction.json
            else LiveReadioProgress(
                chapters=preparation.inspection.chapters,
                selected_chapters=resolved.request.chapters,
                workflow=preflight.workflow,
            )
            if interaction.live_progress
            else LineReadioProgress(
                chapters=preparation.inspection.chapters,
                selected_chapters=resolved.request.chapters,
            )
        )
        try:
            result = coordinator.execute(prepared, on_progress=progress)
        except Exception:
            progress.close(success=False)
            raise
        else:
            progress.close(success=True)
        return preparation, preflight, result, spacy_model, progress.elapsed_seconds

    preparation, preflight, result, spacy_model, elapsed_seconds = _run(
        action, debug=debug, suggest_doctor=not json_mode
    )
    if result is None:
        return
    if json_mode:
        _json_dump(
            {
                "source": str(source),
                "project": str(preparation.paths.root),
                "configuration_variant": preflight.setup.preparation.paths.variant_key,
                "reused_setup": preparation.reused,
                "spacy_model": None if spacy_model is None else asdict(spacy_model),
                "request": asdict(preflight.setup.request),
                "workflow": _workflow_payload(preflight.workflow),
                "result": asdict(result),
                "warnings": (
                    ["--new-variant is deprecated; use the narration commands."]
                    if new_variant
                    else []
                ),
            }
        )
    else:
        render_completion(
            result,
            _output,
            elapsed_seconds=elapsed_seconds,
            configuration_variant=preflight.setup.preparation.paths.variant_key,
            retention_policy=preflight.setup.request.retention_policy,
        )


@metadata_app.command("show")
def metadata_show(
    project: Annotated[Path, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Show effective source metadata and saved TTSForge overrides."""
    metadata_service = MetadataApplicationService(_service()[1])
    view = _run(
        lambda: metadata_service.show(ProjectPaths.for_root(project.expanduser())),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump(asdict(view))
        return
    _output.print(f"Project: {view.project}")
    for name, value in asdict(view.effective).items():
        _output.print(f"{name.replace('_', ' ').title()}: {value or 'not set'}")


@metadata_app.command("set")
def metadata_set(
    project: Annotated[Path, typer.Argument()],
    title: Annotated[str | None, typer.Option("--title")] = None,
    subtitle: Annotated[str | None, typer.Option("--subtitle")] = None,
    author: Annotated[str | None, typer.Option("--author")] = None,
    narrator: Annotated[str | None, typer.Option("--narrator")] = None,
    series: Annotated[str | None, typer.Option("--series")] = None,
    series_number: Annotated[str | None, typer.Option("--series-number")] = None,
    language: Annotated[str | None, typer.Option("--language")] = None,
    publisher: Annotated[str | None, typer.Option("--publisher")] = None,
    year: Annotated[str | None, typer.Option("--year")] = None,
    cover: Annotated[Path | None, typer.Option("--cover")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Persist project-wide audiobook metadata overrides."""
    updates = {
        name: value
        for name, value in (
            ("title", title),
            ("subtitle", subtitle),
            ("author", author),
            ("narrator", narrator),
            ("series", series),
            ("series_number", series_number),
            ("language", language),
            ("publisher", publisher),
            ("year", year),
            ("cover", cover),
        )
        if value is not None
    }
    metadata_service = MetadataApplicationService(_service()[1])
    view = _run(
        lambda: metadata_service.set(
            ProjectPaths.for_root(project.expanduser()), updates
        ),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump(asdict(view))
    else:
        _output.print(f"Updated audiobook metadata in {view.project}.")


@metadata_app.command("validate")
def metadata_validate(
    project: Annotated[Path, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Validate effective audiobook metadata."""
    metadata_service = MetadataApplicationService(_service()[1])
    report = _run(
        lambda: metadata_service.validate(ProjectPaths.for_root(project.expanduser())),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump(asdict(report))
    else:
        _output.print(
            "Audiobook metadata is valid."
            if report.valid
            else "Audiobook metadata has errors."
        )
        for finding in report.findings:
            _output.print(f"{finding.severity}: {finding.message}")
    if not report.valid:
        raise typer.Exit(code=1)


def _chapter_table(chapters: tuple[ChapterStatusView, ...]) -> Table:
    table = Table("#", "Chapter", "Characters", "Selected", "Workflow")
    for chapter in chapters:
        char_count = "" if chapter.char_count is None else f"{chapter.char_count:,}"
        table.add_row(
            str(chapter.number),
            chapter.title,
            char_count,
            "yes" if chapter.selected else "no",
            chapter.workflow_state or "",
        )
    return table


@chapters_app.command("list")
def chapters_list(
    source_or_project: Annotated[Path, typer.Argument(exists=True, readable=True)],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List chapters from a source book or saved project."""
    chapter_service = ChapterApplicationService(_service()[1])
    chapters = _run(
        lambda: chapter_service.list(source_or_project.expanduser()),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump([asdict(chapter) for chapter in chapters])
    else:
        _output.print(_chapter_table(chapters))


@chapters_app.command("status")
def chapters_status(
    project: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Show selected chapters and matching Readio workflow states."""
    chapter_service = ChapterApplicationService(_service()[1])
    chapters = _run(
        lambda: chapter_service.status(ProjectPaths.for_root(project.expanduser())),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump([asdict(chapter) for chapter in chapters])
    else:
        _output.print(_chapter_table(chapters))


@chapters_app.command("select")
def chapters_select(
    project: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    selection: Annotated[str, typer.Argument()],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Validate a project's existing chapter selection without changing its scope."""
    chapter_service = ChapterApplicationService(_service()[1])
    selected = _run(
        lambda: chapter_service.select(
            ProjectPaths.for_root(project.expanduser()), selection
        ),
        debug=debug,
        failure_code=2,
    )
    if json_mode:
        _json_dump(asdict(selected))
    else:
        _output.print(
            f"Project {selected.project} already selects chapters {selected.selection}."
        )


@app.command("check")
def check_audiobook(
    project: Annotated[Path, typer.Argument()],
    narration: Annotated[str | None, typer.Option("--narration")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Run product-level audiobook quality checks."""

    def check() -> AudiobookQcReport:
        backend, audiobook = _service()
        narrations = NarrationApplicationService(
            audiobook, CatalogApplicationService(backend)
        )
        return QcApplicationService(audiobook, narrations).check(
            ProjectPaths.for_root(project.expanduser()), narration
        )

    report = _run(check, debug=debug, failure_code=2)
    if json_mode:
        _json_dump(asdict(report))
    else:
        _output.print(
            f"Audiobook QC {'passed' if report.passed else 'failed'} "
            f"for {report.project}."
        )
        for finding in report.findings:
            _output.print(f"{finding.severity}: {finding.id}: {finding.message}")
    if any(
        finding.id in {"project.primary_missing", "project.primary_invalid"}
        for finding in report.findings
    ):
        raise typer.Exit(code=2)
    if not report.passed:
        raise typer.Exit(code=1)


def _project_paths_for_narration(
    project: Path,
    narration: str | None,
    service: AudiobookApplicationService,
) -> ProjectPaths:
    root = project.expanduser()
    root_paths = ProjectPaths.for_root(root)
    if narration is None:
        return root_paths
    try:
        identifier = NarrationId(narration).value
    except ValueError as error:
        raise InputValidationError(str(error)) from error
    if identifier == "primary":
        return root_paths
    variant_paths = ProjectPaths.for_variant(root, identifier)
    variants_root = root / "variants"
    if any(
        path.is_symlink()
        for path in (
            variants_root,
            variant_paths.setup_root,
            variant_paths.intent,
            variant_paths.profile,
        )
    ):
        raise InputValidationError(
            f"Narration {identifier!r} contains a symlinked setup path."
        )
    variants = {item.variant_key: item for item in service.list_variants(root_paths)}
    variant = variants.get(identifier)
    if variant is None:
        raise InputValidationError(
            f"Narration {identifier!r} does not exist in {root}."
        )
    if variant.error is not None:
        raise InputValidationError(
            f"Narration {identifier!r} has an invalid saved setup: {variant.error}"
        )
    return variant_paths


@app.command("storage")
def storage(
    project: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    narration: Annotated[str | None, typer.Option("--narration")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect generated intermediate audio without changing project files."""

    def inspect() -> Mapping[str, object]:
        backend, service = _service()
        paths = _project_paths_for_narration(project, narration, service)
        request = service.load_saved_setup(paths)
        if request is None:
            raise OperationConflictError(
                f"No saved TTSForge setup exists in {paths.root}."
            )
        return backend.inspect_audio_storage(paths, request)

    payload = _run(inspect, debug=debug, failure_code=2)
    if json_mode:
        _json_dump(payload)
    else:
        render_storage_summary(payload, _output)


@app.command("clean")
def clean(
    project: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    narration: Annotated[str | None, typer.Option("--narration")] = None,
    keep_audio: Annotated[
        RetentionPolicy | None,
        typer.Option("--keep-audio", help="Retention scope: final, rendered, or all."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview cleanup without removing audio."),
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Remove eligible generated intermediate audio after verifying the final output."""

    def prepare() -> tuple[Any, RetentionPolicy, Mapping[str, object], Any | None]:
        backend, service = _service()
        paths = _project_paths_for_narration(project, narration, service)
        request = service.load_saved_setup(paths)
        if request is None:
            raise OperationConflictError(
                f"No saved TTSForge setup exists in {paths.root}."
            )
        policy = keep_audio or load_retention_preference(paths.root) or "all"
        if policy == "all":
            storage_payload = backend.inspect_audio_storage(paths, request)
            return backend, policy, storage_payload, None
        plan = backend.plan_audio_cleanup(paths, request, policy)
        return backend, policy, {}, plan

    backend, policy, storage_payload, plan = _run(prepare, debug=debug, failure_code=2)
    if policy == "all":
        payload = {
            "dry_run": dry_run,
            "policy": policy,
            "cleaned": False,
            "reason": "The selected policy retains all intermediate audio.",
            "inspection": storage_payload,
        }
        if json_mode:
            _json_dump(payload)
        else:
            render_storage_summary(storage_payload, _output)
            _output.print(
                "Audio retention is Keep all audio. No cleanup was performed."
            )
        return
    if plan is None:
        raise RuntimeError("The cleanup plan was not created.")

    plan_payload = plan.to_dict()
    candidate_groups = cast(Any, plan_payload["candidate_artifact_ids"])
    candidate_count = len(candidate_groups["audiocompose"]) + sum(
        len(artifact_ids) for artifact_ids in candidate_groups["voicerender"].values()
    )
    if not json_mode:
        render_cleanup_plan(plan_payload, _output)
    if dry_run:
        if json_mode:
            _json_dump({"dry_run": True, "plan": plan_payload, "result": None})
        else:
            _output.print("Dry run: no files were removed.")
        return

    confirmed = yes
    if not confirmed and candidate_count > 0:
        interaction = resolve_interaction_mode(
            json_mode=json_mode,
            assume_yes=False,
            force_non_interactive=False,
        )
        if interaction.interactive:
            confirmed = typer.confirm(
                f"Remove {candidate_count} eligible intermediate audio artifacts?",
                default=False,
            )
    if not confirmed and candidate_count > 0:
        payload = {
            "dry_run": False,
            "confirmed": False,
            "plan": plan_payload,
            "result": None,
        }
        if json_mode:
            _json_dump(payload)
        else:
            _output.print(
                "Cleanup was not confirmed. No files were removed. "
                "Use --yes to authorize it."
            )
        return

    result = backend.execute_audio_cleanup(plan).to_dict()
    if json_mode:
        _json_dump(
            {
                "dry_run": False,
                "confirmed": confirmed,
                "plan": plan_payload,
                "result": result,
            }
        )
    else:
        render_cleanup_result(result, _output)


@app.command("list")
def list_chapters(
    source: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List the chapters discovered in a source book."""
    inspection = _run(lambda: _service()[1].inspect_book(source), debug=debug)
    if json_mode:
        _json_dump(_inspection_payload(inspection))
    else:
        render_source_list(inspection, _output)


@app.command()
def info(
    source: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    project: Annotated[Path | None, typer.Option("--project")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Show source metadata and any saved audiobook setup."""

    def action() -> tuple[
        BookInspectionView,
        ProjectPaths,
        AudiobookRequest | None,
        tuple[ProjectVariantView, ...],
    ]:
        _, service = _service()
        inspection = service.inspect_book(source)
        paths = ProjectPaths.for_source(source, project)
        saved = service.load_saved_setup(paths)
        if saved is not None and saved.source.resolve() != source.resolve():
            raise OperationConflictError(
                f"Project {paths.root} is configured for a different source."
            )
        variants = service.list_variants(paths, source=source)
        return inspection, paths, saved, variants

    inspection, paths, saved, variants = _run(action, debug=debug)
    if json_mode:
        payload = _inspection_payload(inspection)
        payload["project"] = str(paths.root)
        payload["saved_setup"] = None if saved is None else asdict(saved)
        payload["variants"] = [asdict(variant) for variant in variants]
        _json_dump(payload)
    else:
        render_source_info(inspection, paths.root, saved, _output, variants=variants)


@app.command()
def status(
    source: Annotated[Path | None, typer.Argument()] = None,
    project: Annotated[Path | None, typer.Option("--project")] = None,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Inspect the saved workflow for a source or project directory."""
    if source is None:
        paths = ProjectPaths.for_root(project or Path.cwd())
    else:
        paths = ProjectPaths.for_source(source, project)

    def action() -> WorkflowPlanView:
        service = _service()[1]
        if source is not None:
            saved = service.load_saved_setup(paths)
            if saved is not None and saved.source.resolve() != source.resolve():
                raise OperationConflictError(
                    f"Project {paths.root} is configured for a different source."
                )
        return service.status(paths)

    plan = _run(action, debug=debug)
    if json_mode:
        _json_dump(_workflow_payload(plan))
    else:
        _output.print(f"Project: {paths.root}")
        _output.print(
            f"Workspace: {plan.workspace or 'not available'} ({plan.workspace_mode})"
        )
        render_workflow(plan, _output)


def _catalog_command(
    label: str,
    values: tuple[object, ...],
    *,
    view: Callable[[object], CatalogChoiceView | None],
    json_mode: bool,
) -> None:
    items = tuple(choice for value in values if (choice := view(value)) is not None)
    if json_mode:
        _json_dump([asdict(item) for item in items])
    else:
        render_catalog(label, items, _output)


@app.command()
def engines(
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List engines exposed by Readio's public discovery API."""
    values = _run(lambda: tuple(_service()[0].list_engines()), debug=debug)
    _catalog_command("Engines", values, view=engine_choice_view, json_mode=json_mode)


@app.command()
def targets(
    engine: Annotated[str, typer.Option("--engine")],
    language: Annotated[str | None, typer.Option("--language")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List runnable targets for an engine."""
    values = _run(
        lambda: tuple(
            _service()[0].list_targets(
                engine=engine,
                language=language,
                offline=offline,
                refresh=refresh,
            )
        ),
        debug=debug,
    )
    _catalog_command("Targets", values, view=target_choice_view, json_mode=json_mode)


@app.command()
def voices(
    engine: Annotated[str | None, typer.Option("--engine")] = None,
    target: Annotated[str | None, typer.Option("--target")] = None,
    language: Annotated[str | None, typer.Option("--language")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    json_mode: Annotated[bool, typer.Option("--json")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """List voices available for an engine target."""

    def discover() -> tuple[object, ...]:
        backend = _service()[0]
        return tuple(
            backend.list_voices(
                engine=engine,
                target=target,
                language=language,
                offline=offline,
                refresh=refresh,
            )
        )

    values = _run(discover, debug=debug)
    _catalog_command(
        "Voices",
        values,
        view=voice_choice_view,
        json_mode=json_mode,
    )


@app.command()
def serve(
    *,
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", min=0, max=65535)] = 8765,
    token: Annotated[str, typer.Option("--token", envvar="TTSFORGE_TOKEN")],
    state_dir: Annotated[Path | None, typer.Option("--state-dir")] = None,
    allow_origin: Annotated[
        list[str] | None,
        typer.Option("--allow-origin", help="Explicitly allow a browser origin."),
    ] = None,
    log_level: Annotated[
        Literal["critical", "error", "warning", "info", "debug", "trace"],
        typer.Option("--log-level"),
    ] = "info",
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    """Run the optional TTSForge Studio local API through the server addon."""
    args = [
        "start",
        "--host",
        host,
        "--port",
        str(port),
        "--token",
        token,
        "--log-level",
        log_level,
    ]
    if state_dir is not None:
        args.extend(("--state-dir", str(state_dir)))
    for origin in allow_origin or ():
        args.extend(("--allow-origin", origin))
    if debug:
        args.append("--debug")
    _server_addon_command(args, prog_name="ttsforge serve")


__all__ = [
    "app",
    "cli_main",
    "convert",
    "engines",
    "info",
    "list_chapters",
    "serve",
    "status",
    "targets",
    "voices",
]


def cli_main() -> None:
    """Run the installed TTSForge command."""
    app(prog_name="ttsforge")
