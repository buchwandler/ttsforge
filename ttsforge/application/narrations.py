"""TTSForge-owned narration identities and project operations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..chapter_selection import normalize_chapter_selection
from .catalog import TargetChoiceView
from .errors import (
    InputValidationError,
    OperationConflictError,
    ProjectScopeConflictError,
)
from .models import (
    AudiobookRequest,
    InputOverrides,
    NarrationId,
    NarrationState,
    NarrationView,
    ProjectPaths,
    PronunciationSelection,
    ResolvedSetup,
    SetupPreparation,
    WorkflowPlanView,
)
from .serialization import json_value

if TYPE_CHECKING:
    from .catalog_service import CatalogApplicationService
    from .service import AudiobookApplicationService


_SHARED_SETTINGS = frozenset(
    {"chapters", "language", "spacy", "speech_profile", "pause_timing"}
)


_VARIANT_LOCK_NAME = ".narration.lock"
_AUDIOEXPORT_SIDECAR_SUFFIX = ".audioexport.json"
_MAX_OUTPUT_NAME_BYTES = 220


@contextmanager
def _exclusive_variant_lock(root: Path) -> Iterator[None]:
    if root.is_symlink() or not root.is_dir():
        raise InputValidationError(
            "The TTSForge project root must be a real directory."
        )
    variants_root = root / "variants"
    variants_root.mkdir(mode=0o700, exist_ok=True)
    if variants_root.is_symlink() or not variants_root.is_dir():
        raise InputValidationError(
            "Narration storage must be a real variants directory."
        )
    lock_path = variants_root / _VARIANT_LOCK_NAME
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as error:
        raise InputValidationError(
            f"Cannot safely open narration lock: {error}"
        ) from error
    locked = False
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise InputValidationError("Narration lock must be a regular file.")
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"x")
            os.lseek(descriptor, 0, os.SEEK_SET)
            windows_lock = getattr(msvcrt, "locking")  # noqa: B009
            lock_type = getattr(msvcrt, "LK_LOCK")  # noqa: B009
            windows_lock(descriptor, lock_type, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                windows_lock = getattr(msvcrt, "locking")  # noqa: B009
                lock_type = getattr(msvcrt, "LK_UNLCK")  # noqa: B009
                windows_lock(descriptor, lock_type, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _changed_shared_settings(
    audiobook: AudiobookApplicationService,
    request: AudiobookRequest,
    saved: AudiobookRequest,
    overrides: InputOverrides,
) -> tuple[str, ...]:
    changed: list[str] = []
    inspection = None
    for field_name in _SHARED_SETTINGS:
        if not overrides.includes(field_name):
            continue
        if field_name == "chapters":
            if request.chapters is None:
                continue
            if inspection is None:
                inspection = audiobook.inspect_book(request.source)
            try:
                value = normalize_chapter_selection(
                    request.chapters, len(inspection.chapters)
                )
            except ValueError as exc:
                raise InputValidationError(str(exc)) from exc
        elif field_name == "pause_timing":
            value = request.pause_timing or "fixed"
        else:
            value = getattr(request, field_name)
        saved_value = getattr(saved, field_name)
        if field_name == "pause_timing":
            saved_value = saved.pause_timing or "fixed"
        if value != saved_value:
            changed.append(field_name)
    return tuple(sorted(changed))


class NarrationApplicationService:
    """Own narration identity while Readio continues to own rendering workflows."""

    def __init__(
        self,
        audiobook: AudiobookApplicationService,
        catalog: CatalogApplicationService,
    ) -> None:
        self._audiobook = audiobook
        self._catalog = catalog

    def prepare_setup(
        self,
        request: AudiobookRequest,
        overrides: InputOverrides,
        *,
        interactive: bool = True,
        baseline_id: str | None = None,
    ) -> SetupPreparation:
        if not request.new_variant:
            raise InputValidationError(
                "Narration setup requires an additional-narration request."
            )
        if request.fresh:
            raise InputValidationError("--new-variant cannot be combined with --fresh.")
        if request.rebuild_from in {"convert", "compile"}:
            raise InputValidationError(
                "--new-variant cannot be combined with --rebuild-from "
                "convert or compile."
            )

        paths = ProjectPaths.for_source(request.source, request.project)
        saved = self._baseline_setup(
            paths,
            baseline_id,
            request=request,
            overrides=overrides,
            allow_changed_speech_profile=overrides.includes("speech_profile"),
        )
        if saved.source.resolve() != request.source.resolve():
            raise OperationConflictError(
                f"Project {paths.root} is configured for a different source."
            )

        changed = _changed_shared_settings(self._audiobook, request, saved, overrides)
        if overrides.includes("speech_profile"):
            changed = tuple(name for name in changed if name != "speech_profile")
        if changed:
            flags = ", ".join(f"--{name.replace('_', '-')}" for name in changed)
            raise ProjectScopeConflictError(
                f"--new-variant cannot change {flags}: these settings affect shared "
                "source preparation or compile state. Use a separate project with "
                "--project or the normal rebuild workflow."
            )

        base_request = replace(
            request,
            chapters=saved.chapters,
            language=saved.language,
            spacy=saved.spacy,
            pause_timing=saved.pause_timing,
            new_variant=False,
        )
        if not overrides.includes("speech_profile"):
            base_request = replace(base_request, speech_profile=saved.speech_profile)
        synthesis_fields = {
            "engine",
            "target",
            "voice",
            "engine_options",
            "pronunciation",
            "speed",
        }
        generic_fields = (overrides.fields - _SHARED_SETTINGS) | synthesis_fields
        if overrides.includes("speech_profile"):
            generic_fields |= {"speech_profile"}
        generic_overrides = InputOverrides(generic_fields)
        preparation = self._audiobook.prepare_setup(
            base_request,
            generic_overrides,
            interactive=interactive,
        )
        missing = [
            name
            for name in ("engine", "target")
            if getattr(preparation.request, name) is None
        ]
        if missing and not interactive:
            selectors = " and ".join(f"--{name}" for name in missing)
            raise InputValidationError(
                f"--new-variant in non-interactive mode requires explicit {selectors}."
            )
        origins = replace(
            preparation.origins,
            explicit=overrides.fields,
            project=preparation.origins.project - overrides.fields,
            derived=preparation.origins.derived - overrides.fields,
        )
        return replace(
            preparation,
            request=replace(preparation.request, new_variant=True),
            origins=origins,
        )

    def list(
        self, paths: ProjectPaths, *, source: Path | None = None
    ) -> tuple[NarrationView, ...]:
        narrations: list[NarrationView] = []
        try:
            primary = self._audiobook.load_saved_setup(paths)
        except Exception as exc:  # noqa: BLE001 - preserve inventory when one setup is malformed
            primary = None
            narrations.append(
                NarrationView(
                    id="primary",
                    display_name="Primary narration",
                    primary=True,
                    error=f"Invalid setup: {exc}",
                    state="unknown",
                )
            )
        if primary is not None:
            display_name, metadata_error, metadata_identity = _read_display_name(paths)
            state, export_available, status_error = self._status_for_setup(
                paths, primary
            )
            errors = tuple(error for error in (metadata_error, status_error) if error)
            narrations.append(
                NarrationView(
                    id="primary",
                    display_name=display_name or "Primary narration",
                    primary=True,
                    output=primary.output,
                    engine=primary.engine,
                    target=primary.target,
                    voice=primary.voice,
                    error="; ".join(errors) or None,
                    state=state,
                    export_available=export_available,
                )
            )

        for variant in self._audiobook.list_variants(
            paths, source=source or (primary.source if primary is not None else None)
        ):
            variant_paths = ProjectPaths.for_variant(paths.root, variant.variant_key)
            display_name, metadata_error, metadata_identity = _read_display_name(
                variant_paths
            )
            variant_state: NarrationState = "unknown"
            variant_export_available: bool | None = None
            status_error = None
            if variant.error is None:
                try:
                    saved = self._audiobook.load_saved_setup(variant_paths)
                except Exception as exc:  # noqa: BLE001 - one malformed variant must not hide others
                    status_error = f"Invalid setup: {exc}"
                else:
                    if saved is not None:
                        (
                            variant_state,
                            variant_export_available,
                            status_error,
                        ) = self._status_for_setup(variant_paths, saved)
                        if (
                            metadata_identity is not None
                            and metadata_identity != _configuration_identity(saved)
                        ):
                            status_error = (
                                "Saved config or speech-profile contents changed."
                            )
            errors = tuple(
                error
                for error in (variant.error, metadata_error, status_error)
                if error
            )
            narrations.append(
                NarrationView(
                    id=variant.variant_key,
                    display_name=display_name
                    or _default_display_name(
                        variant.engine, variant.target, variant.voice
                    ),
                    primary=False,
                    output=variant.output,
                    engine=variant.engine,
                    target=variant.target,
                    voice=variant.voice,
                    error="; ".join(errors) or None,
                    state=variant_state,
                    export_available=variant_export_available,
                )
            )
        return tuple(narrations)

    @staticmethod
    def _workflow_summary(
        workflow: WorkflowPlanView,
    ) -> tuple[NarrationState, bool | None]:
        if not workflow.steps:
            return "unknown", None
        steps = {step.stage: step for step in workflow.steps}
        states = {step.state for step in workflow.steps}
        export = steps.get("export")
        export_available: bool | None = None
        if export is not None:
            if export.state == "complete":
                export_available = True
            elif export.state in {
                "not_started",
                "partial",
                "stale",
                "blocked",
                "error",
                "failed",
            }:
                export_available = False
        if "running" in states:
            state: NarrationState = "running"
        elif states.intersection({"error", "failed"}):
            state = "failed"
        elif "stale" in states:
            state = "stale"
        elif export_available is True:
            state = "complete"
        elif states.intersection({"partial", "complete"}):
            state = "partial"
        elif states and states <= {"not_started"}:
            state = "not_started"
        else:
            state = "unknown"
        return state, export_available

    def _status_for_setup(
        self, paths: ProjectPaths, saved: AudiobookRequest
    ) -> tuple[NarrationState, bool | None, str | None]:
        try:
            workflow = self._audiobook.inspect_saved_setup(paths, saved)
        except Exception as exc:  # noqa: BLE001 - discovery remains available on provider errors
            return "unknown", None, f"Workflow status unavailable: {exc}"
        state, export_available = self._workflow_summary(workflow)
        return state, export_available, None

    def get(self, paths: ProjectPaths, narration_id: str) -> NarrationView:
        try:
            identifier = NarrationId(narration_id).value
        except ValueError as exc:
            raise InputValidationError(str(exc)) from exc
        for narration in self.list(paths):
            if narration.id == identifier:
                return narration
        raise InputValidationError(
            f"Narration {identifier!r} does not exist in {paths.root}."
        )

    def _baseline_setup(
        self,
        paths: ProjectPaths,
        baseline_id: str | None,
        *,
        request: AudiobookRequest | None = None,
        overrides: InputOverrides | None = None,
        allow_changed_speech_profile: bool = False,
    ) -> AudiobookRequest:
        primary_error: Exception | None = None
        try:
            primary = self._audiobook.load_saved_setup(paths)
        except Exception as exc:  # noqa: BLE001 - a valid additional narration may remain usable
            primary = None
            primary_error = exc
        variants = self._audiobook.list_variants(
            paths, source=primary.source if primary is not None else None
        )
        available = {item.variant_key: item for item in variants if item.error is None}
        identifiers = (["primary"] if primary is not None else []) + sorted(available)
        if baseline_id is None and request is not None:
            matching: list[str] = []
            for identifier in sorted(available):
                variant_paths = ProjectPaths.for_variant(paths.root, identifier)
                saved_variant = self._audiobook.load_saved_setup(variant_paths)
                if saved_variant is None:
                    continue
                _, metadata_error, stored_identity = _read_display_name(variant_paths)
                current_identity = _configuration_identity(saved_variant)
                if metadata_error is not None or (
                    stored_identity is not None and stored_identity != current_identity
                ):
                    continue
                if overrides is not None and _matches_explicit_configuration(
                    request, saved_variant, overrides
                ):
                    matching.append(identifier)
            if len(matching) == 1:
                baseline_id = matching[0]
        if baseline_id is None:
            if not identifiers:
                detail = f" ({primary_error})" if primary_error is not None else ""
                raise InputValidationError(
                    "--new-variant requires an existing TTSForge project. "
                    f"Run the normal conversion first.{detail}"
                )
            if len(identifiers) > 1:
                choices = ", ".join(identifiers)
                raise InputValidationError(
                    f"Choose a baseline narration with --baseline from: {choices}."
                )
            baseline_id = identifiers[0]
        try:
            baseline_id = NarrationId(baseline_id).value
        except ValueError as exc:
            raise InputValidationError(str(exc)) from exc
        if baseline_id == "primary":
            if primary is None:
                detail = f" {primary_error}" if primary_error is not None else ""
                raise InputValidationError(
                    f"Primary narration is unavailable in {paths.root}.{detail}"
                )
            return primary
        if baseline_id not in available:
            choices = ", ".join(identifiers) or "none"
            raise InputValidationError(
                f"Baseline narration {baseline_id!r} does not exist in {paths.root}. "
                f"Available baselines: {choices}."
            )
        variant_paths = ProjectPaths.for_variant(paths.root, baseline_id)
        saved = self._audiobook.load_saved_setup(variant_paths)
        if saved is None:
            raise OperationConflictError(
                f"Baseline narration {baseline_id!r} has no saved setup."
            )
        _, metadata_error, stored_identity = _read_display_name(variant_paths)
        if metadata_error is not None:
            raise OperationConflictError(
                f"Baseline narration {baseline_id!r} has invalid TTSForge metadata."
            )
        if stored_identity is not None and stored_identity != _configuration_identity(
            saved
        ):
            changed_fields = _identity_changed_fields(
                stored_identity, _configuration_identity(saved)
            )
            if changed_fields == {"speech_profile"} and allow_changed_speech_profile:
                return saved
            raise OperationConflictError(
                f"Baseline narration {baseline_id!r} changed since it was created. "
                "Explicitly select --speech-profile to use its current contents, "
                "or choose an available profile that restores the saved contents."
            )
        return saved

    def create(
        self,
        paths: ProjectPaths,
        *,
        display_name: str,
        engine: str,
        target: str,
        voice: str | None = None,
        engine_options: dict[str, object] | None = None,
        pronunciation: PronunciationSelection | None = None,
        speed: float | None = None,
        output: Path | None = None,
        baseline_id: str | None = None,
        speech_profile: Path | None = None,
    ) -> NarrationView:
        display_name = display_name.strip()
        if not display_name:
            raise InputValidationError("Narration display name cannot be empty.")
        if not engine or not target:
            raise InputValidationError(
                "Narration creation requires an engine and target."
            )
        baseline_request = None
        baseline_overrides = None
        if baseline_id is None:
            try:
                primary = self._audiobook.load_saved_setup(paths)
            except Exception:  # noqa: BLE001 - baseline lookup reports unavailable projects
                primary = None
            if primary is not None:
                baseline_request = replace(
                    primary,
                    engine=engine,
                    target=target,
                    voice=voice,
                    new_variant=True,
                )
                match_fields = {"engine", "target", "voice"}
                if engine_options is not None:
                    baseline_request = replace(
                        baseline_request, engine_options=engine_options
                    )
                    match_fields.add("engine_options")
                if pronunciation is not None:
                    baseline_request = replace(
                        baseline_request, pronunciation=pronunciation
                    )
                    match_fields.add("pronunciation")
                if speed is not None:
                    baseline_request = replace(baseline_request, speed=speed)
                    match_fields.add("speed")
                if speech_profile is not None:
                    baseline_request = replace(
                        baseline_request, speech_profile=speech_profile
                    )
                    match_fields.add("speech_profile")
                baseline_overrides = InputOverrides(frozenset(match_fields))
        base = self._baseline_setup(
            paths,
            baseline_id,
            request=baseline_request,
            overrides=baseline_overrides,
            allow_changed_speech_profile=speech_profile is not None,
        )

        compatible_baseline = engine == base.engine and target == base.target
        selected_engine_options = (
            engine_options
            if engine_options is not None
            else base.engine_options
            if compatible_baseline
            else {}
        )
        selected_pronunciation = (
            pronunciation
            if pronunciation is not None
            else base.pronunciation
            if compatible_baseline
            else PronunciationSelection()
        )
        selected_speed = (
            speed if speed is not None else base.speed if compatible_baseline else None
        )
        request = replace(
            base,
            project=paths.root,
            engine=engine,
            target=target,
            voice=voice,
            engine_options=selected_engine_options,
            pronunciation=selected_pronunciation,
            speed=selected_speed,
            speech_profile=(
                speech_profile if speech_profile is not None else base.speech_profile
            ),
            output=output or base.output,
            new_variant=True,
        )
        fields = {
            "engine",
            "target",
            "voice",
            "engine_options",
            "pronunciation",
            "speed",
        }
        if speech_profile is not None:
            fields.add("speech_profile")
        if output is not None:
            fields.add("output")
        preparation = self.prepare_setup(
            request,
            InputOverrides(frozenset(fields)),
            interactive=False,
            baseline_id=baseline_id,
        )
        selected = preparation.request
        self.validate_selection(selected)
        resolved = self.create_from_preparation(
            preparation, selected, display_name=display_name
        )
        from .service import require_runnable_workflow

        require_runnable_workflow(self._audiobook.preflight(resolved).workflow)
        return self.get(paths, resolved.preparation.paths.variant_key or "primary")

    def create_from_preparation(
        self,
        preparation: SetupPreparation,
        selected: AudiobookRequest,
        *,
        display_name: str | None = None,
    ) -> ResolvedSetup:
        with _exclusive_variant_lock(preparation.paths.root):
            return self._create_from_preparation_locked(
                preparation, selected, display_name=display_name
            )

    def _create_from_preparation_locked(
        self,
        preparation: SetupPreparation,
        selected: AudiobookRequest,
        *,
        display_name: str | None = None,
    ) -> ResolvedSetup:
        if not selected.new_variant:
            raise InputValidationError(
                "Narration creation requires a new-narration request."
            )
        base = self._audiobook.load_saved_setup(preparation.paths)
        if base is None:
            raise OperationConflictError(
                f"A new narration requires an existing TTSForge project in "
                f"{preparation.paths.root}."
            )
        if _configuration_identity(base) == _configuration_identity(selected):
            existing_request = replace(
                base,
                rebuild_from=selected.rebuild_from or base.rebuild_from,
                replace_output=selected.replace_output or base.replace_output,
            )
            return self._audiobook.resolve_saved_setup(
                replace(preparation, request=existing_request), existing_request
            )
        selected_name = (
            display_name
            or _default_display_name(selected.engine, selected.target, selected.voice)
        ).strip()
        if not selected_name:
            raise InputValidationError("Narration display name cannot be empty.")

        selected_identity = _configuration_identity(selected)
        for variant in self._audiobook.list_variants(
            preparation.paths, source=selected.source
        ):
            if variant.error is not None:
                continue
            saved_paths = ProjectPaths.for_variant(
                preparation.paths.root, variant.variant_key
            )
            saved_variant = self._audiobook.load_saved_setup(saved_paths)
            if (
                saved_variant is None
                or _configuration_identity(saved_variant) != selected_identity
            ):
                continue
            _, metadata_error, stored_identity = _read_display_name(saved_paths)
            if metadata_error is not None:
                raise OperationConflictError(
                    "A compatible narration has invalid metadata. "
                    "The existing narration was left unchanged."
                )
            if stored_identity is not None and stored_identity != selected_identity:
                raise OperationConflictError(
                    "A compatible narration's saved configuration changed. "
                    "The existing narration was left unchanged."
                )
            existing_request = replace(
                saved_variant,
                rebuild_from=selected.rebuild_from or saved_variant.rebuild_from,
                replace_output=selected.replace_output or saved_variant.replace_output,
            )
            existing_preparation = replace(
                preparation, paths=saved_paths, request=existing_request
            )
            return self._audiobook.resolve_saved_setup(
                existing_preparation, existing_request
            )
        narration_id = _configuration_variant_key(selected)
        variant_paths = ProjectPaths.for_variant(preparation.paths.root, narration_id)
        existing = None
        if os.path.lexists(variant_paths.setup_root):
            if not variant_paths.setup_root.is_symlink():
                try:
                    existing = self._audiobook.load_saved_setup(variant_paths)
                except Exception:  # noqa: BLE001 - malformed identity is never overwritten
                    existing = None
            if (
                existing is not None
                and _configuration_identity(existing) == selected_identity
            ):
                _, metadata_error, stored_identity = _read_display_name(variant_paths)
                if metadata_error is not None or (
                    stored_identity is not None and stored_identity != selected_identity
                ):
                    raise OperationConflictError(
                        "A compatible narration has invalid or changed metadata. "
                        "The existing narration was left unchanged."
                    )
                existing_preparation = replace(
                    preparation, paths=variant_paths, request=existing
                )
                return self._audiobook.resolve_saved_setup(
                    existing_preparation, existing
                )
            narration_id = _available_variant_key(preparation.paths.root, selected)
            variant_paths = ProjectPaths.for_variant(
                preparation.paths.root, narration_id
            )
            existing = None
        reserved_outputs = {base.output.resolve()} if base.output is not None else set()
        reserved_outputs.update(
            variant.output.resolve()
            for variant in self._audiobook.list_variants(preparation.paths)
            if variant.variant_key != narration_id and variant.output is not None
        )
        selected = _resolve_variant_output(
            preparation,
            selected,
            base,
            existing,
            reserved_outputs,
        )
        selected = replace(selected, project=preparation.paths.root, new_variant=False)
        variant_preparation = replace(
            preparation, paths=variant_paths, request=selected
        )
        resolved = self._audiobook.save_setup(variant_preparation, selected)
        _write_display_name(
            variant_paths,
            narration_id,
            selected_name,
            _configuration_identity(selected),
        )
        return resolved

    def validate_selection(self, request: AudiobookRequest) -> None:
        if request.engine is None or request.target is None or request.language is None:
            return
        targets = self._catalog.targets(
            engine=request.engine,
            language=request.language,
            offline=request.offline,
            refresh=request.refresh,
        )
        selected = next((item for item in targets if item.id == request.target), None)
        if selected is None:
            raise InputValidationError(
                f"Target {request.target!r} is not available for language "
                f"{request.language!r}."
            )
        if selected.reference_only:
            raise InputValidationError(
                f"Target {request.target!r} requires reference audio, "
                "which TTSForge does not support."
            )
        if request.voice is not None:
            voices = self._catalog.voices(
                engine=request.engine,
                target=request.target,
                language=request.language,
                offline=request.offline,
                refresh=request.refresh,
            )
            if not any(item.id == request.voice for item in voices):
                raise InputValidationError(
                    f"Voice {request.voice!r} is not available for target "
                    f"{request.target!r}."
                )
        if (
            request.new_variant
            and request.voice is None
            and selected.voice_count > 0
            and selected.default_voice is None
        ):
            raise InputValidationError(
                f"Narration creation requires --voice for target {request.target!r}, "
                "which has no default voice."
            )
        self._validate_pronunciation(request, selected)

    def _validate_pronunciation(
        self, request: AudiobookRequest, target: TargetChoiceView
    ) -> None:
        selection = request.pronunciation
        if not selection.specified:
            return

        supported = "lexicons" in target.features
        if not supported:
            supported = any(
                engine.id == request.engine and "lexicons" in engine.features
                for engine in self._catalog.engines()
            )
        if not supported:
            raise InputValidationError(
                f"Target {request.target!r} does not advertise pronunciation "
                "lexicon support."
            )

        for selector in selection.lexicons or ():
            entry = self._catalog.inspect_lexicon(
                selector,
                engine=request.engine,
                language=request.language,
                target=request.target,
                offline=request.offline,
                refresh=request.refresh,
            )
            if entry.get("model_support") == "unsupported":
                reason = entry.get("compatibility_reason")
                detail = f" {reason}" if isinstance(reason, str) and reason else ""
                raise InputValidationError(
                    f"Lexicon {selector!r} is unsupported for target "
                    f"{request.target!r}.{detail}"
                )

        for reference in selection.g2lex_files or ():
            if isinstance(reference, Mapping):
                path_value = reference.get("path")
                pinned_sha256 = reference.get("sha256")
            else:
                path_value = reference
                pinned_sha256 = None
            if not isinstance(path_value, (str, Path)):
                raise InputValidationError(
                    "A G2Lex selection requires a local file path."
                )

            inspection = self._catalog.inspect_lexicon_file(
                Path(path_value), engine=request.engine
            )
            if inspection.get("valid") is not True:
                reason = inspection.get("reason")
                detail = f": {reason}" if isinstance(reason, str) and reason else "."
                raise InputValidationError(
                    f"G2Lex file {path_value!s} is invalid{detail}"
                )
            if inspection.get("compatible") is False:
                reason = inspection.get("reason")
                detail = f" {reason}" if isinstance(reason, str) and reason else ""
                raise InputValidationError(
                    f"G2Lex file {path_value!s} is incompatible with target "
                    f"{request.target!r}.{detail}"
                )
            actual_sha256 = inspection.get("sha256")
            if isinstance(pinned_sha256, str) and pinned_sha256:
                expected = pinned_sha256.removeprefix("sha256:").casefold()
                actual = (
                    actual_sha256.removeprefix("sha256:").casefold()
                    if isinstance(actual_sha256, str)
                    else None
                )
                if actual != expected:
                    raise InputValidationError(
                        f"G2Lex file {path_value!s} changed since it was pinned. "
                        "Explicitly repin it before saving."
                    )

    def prepare_render(
        self,
        paths: ProjectPaths,
        narration_id: str,
        *,
        rebuild_from: str | None = None,
        replace_output: bool = False,
    ) -> SetupPreparation:
        narration = self.get(paths, narration_id)
        narration_paths = (
            paths
            if narration.primary
            else ProjectPaths.for_variant(paths.root, narration.id)
        )
        saved = self._audiobook.load_saved_setup(narration_paths)
        if saved is None:
            raise InputValidationError(
                f"Narration {narration.id!r} has no saved setup."
            )
        _, metadata_error, stored_identity = _read_display_name(narration_paths)
        if metadata_error is not None or (
            stored_identity is not None
            and stored_identity != _configuration_identity(saved)
        ):
            raise OperationConflictError(
                "A narration's saved metadata is invalid or changed. "
                "The existing narration was left unchanged."
            )
        if not narration.primary and rebuild_from in {"convert", "compile"}:
            raise InputValidationError(
                "A narration render cannot rebuild shared convert or compile stages."
            )
        request = replace(
            saved,
            project=paths.root,
            new_variant=False,
            rebuild_from=rebuild_from,
            replace_output=replace_output,
        )
        preparation = self._audiobook.prepare_setup(
            request, InputOverrides(), interactive=False
        )
        return replace(preparation, paths=narration_paths, request=request)

    def request_for_render(
        self, paths: ProjectPaths, narration_id: str
    ) -> tuple[AudiobookRequest, InputOverrides]:
        narration = self.get(paths, narration_id)
        narration_paths = (
            paths
            if narration.primary
            else ProjectPaths.for_variant(paths.root, narration.id)
        )
        saved = self._audiobook.load_saved_setup(narration_paths)
        if saved is None:
            raise InputValidationError(
                f"Narration {narration.id!r} has no saved setup."
            )
        request = replace(
            saved,
            project=paths.root,
            new_variant=not narration.primary,
        )
        fields = frozenset(
            {
                "engine",
                "target",
                "voice",
                "engine_options",
                "pronunciation",
                "speed",
                "output",
            }
        )
        return request, InputOverrides(fields)

    def profile_path(self, paths: ProjectPaths, narration_id: str) -> Path:
        request, _ = self.request_for_render(paths, narration_id)
        if request.new_variant:
            return ProjectPaths.for_variant(paths.root, narration_id).profile
        return paths.profile

    def delete(self, paths: ProjectPaths, narration_id: str) -> None:
        narration = self.get(paths, narration_id)
        if narration.primary:
            raise OperationConflictError("The primary narration cannot be deleted.")
        variant_paths = ProjectPaths.for_variant(paths.root, narration.id)
        variants_root = (paths.root / "variants").resolve()
        setup_root = variant_paths.setup_root.resolve()
        if not setup_root.is_relative_to(variants_root):
            raise InputValidationError(
                "Narration storage resolves outside the project variants folder."
            )
        shutil.rmtree(setup_root)


def _configuration_identity(request: AudiobookRequest) -> str:
    identity = {
        "source": request.source.resolve().as_posix(),
        "chapters": request.chapters,
        "language": request.language,
        "spacy": request.spacy,
        "speech_profile": _speech_profile_identity(request.speech_profile),
        "pause_timing": request.pause_timing,
        "engine": request.engine,
        "target": request.target,
        "voice": request.voice,
        "engine_options": json_value(dict(request.engine_options)),
        "pronunciation": json_value(
            {
                "lexicons": request.pronunciation.lexicons,
                "g2lex_files": request.pronunciation.g2lex_files,
                "lexicon_data_policy": request.pronunciation.lexicon_data_policy,
            }
        ),
        "speed": request.speed,
    }
    return json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str)


def _identity_changed_fields(stored: str, current: str) -> set[str]:
    try:
        previous_value = json.loads(stored)
        current_value = json.loads(current)
    except ValueError:
        return {"configuration"}
    if not isinstance(previous_value, dict) or not isinstance(current_value, dict):
        return {"configuration"}
    return {
        key
        for key in previous_value.keys() | current_value.keys()
        if previous_value.get(key) != current_value.get(key)
    }


def _matches_explicit_configuration(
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


def _speech_profile_identity(path: Path | None) -> dict[str, str] | None:
    if path is None:
        return None
    try:
        content = path.read_bytes()
    except OSError:
        return {"state": "unavailable", "path": str(path)}
    return {"sha256": hashlib.sha256(content).hexdigest()}


def _configuration_variant_key(
    request: AudiobookRequest, *, digest_length: int = 8
) -> str:
    serialized = _configuration_identity(request)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:digest_length]
    label = "-".join(
        (request.engine or "", request.target or "", request.voice or "default")
    )
    slug = re.sub(r"[^a-z0-9]+", "-", label.casefold()).strip("-")[:55].rstrip("-")
    return f"{slug}-{digest}" if slug else f"narration-{digest}"


def _available_variant_key(root: Path, request: AudiobookRequest) -> str:
    for digest_length in (12, 16, 24, 32, 48, 64):
        candidate = _configuration_variant_key(request, digest_length=digest_length)
        setup_root = ProjectPaths.for_variant(root, candidate).setup_root
        if not os.path.lexists(setup_root):
            return candidate
    raise OperationConflictError("Cannot reserve a unique narration identity.")


def _resolve_variant_output(
    preparation: SetupPreparation,
    selected: AudiobookRequest,
    base_request: AudiobookRequest,
    existing: AudiobookRequest | None,
    reserved_outputs: set[Path],
) -> AudiobookRequest:
    base_output = base_request.output or base_request.source.with_suffix(".m4b")
    if "output" in preparation.origins.explicit:
        output = selected.output
    else:
        project_root = preparation.paths.root.resolve()
        output_directory = base_output.parent.resolve()
        if output_directory.is_relative_to(project_root):
            output_directory = selected.source.parent.resolve()
        tokens = (
            _safe_filename_token(selected.source.stem),
            _safe_filename_token(selected.engine or "engine"),
            _safe_filename_token(selected.voice or selected.target or "default"),
        )
        stem = _fit_output_stem("_".join(tokens))
        candidate = output_directory / f"{stem}.m4b"
        output = _unused_output_path(
            candidate, reserved_outputs, _configuration_identity(selected)
        )
    if output is None:
        raise InputValidationError("Audiobook output path is required.")
    if output.suffix.casefold() != ".m4b":
        raise InputValidationError("Audiobook output must use the .m4b extension.")
    resolved_output = output.resolve()
    if resolved_output == selected.source.resolve():
        raise InputValidationError("Narration output cannot be the source file.")
    if resolved_output.is_relative_to(preparation.paths.root.resolve()):
        raise InputValidationError(
            "Narration output cannot be inside the TTSForge project."
        )
    if resolved_output == base_output.resolve():
        raise InputValidationError(
            "Narration output must differ from the primary audiobook output."
        )
    if (
        existing is not None
        and existing.output is not None
        and resolved_output == existing.output.resolve()
    ):
        return replace(selected, output=output)
    if _output_is_occupied(output, reserved_outputs):
        raise InputValidationError(
            "Narration output or AudioExport sidecar already exists or is reserved."
        )
    return replace(selected, output=output)


def _safe_filename_token(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value)
    invalid = set('<>:"/|?*') | {chr(92)}
    safe = "".join(
        "-"
        if character in invalid or ord(character) < 32 or ord(character) == 127
        else character
        for character in normalized
    )
    safe = " ".join(safe.split()).strip(" .-_") or "narration"
    device_name = safe.split(".", maxsplit=1)[0].casefold()
    if device_name in {"con", "prn", "aux", "nul"} or re.fullmatch(
        r"(?:com|lpt)[1-9]", device_name
    ):
        safe = f"_{safe}"
    return safe


def _fit_output_stem(stem: str, suffix: str = "") -> str:
    max_bytes = (
        _MAX_OUTPUT_NAME_BYTES
        - len(b".m4b")
        - len(b".audioexport.json")
        - len(suffix.encode("utf-8"))
    )
    encoded = stem.encode("utf-8")[:max_bytes]
    trimmed = encoded.decode("utf-8", errors="ignore").rstrip(" .-_")
    if not trimmed:
        trimmed = "narration"
    return f"{trimmed}{suffix}"


def _path_key(path: Path) -> tuple[str, str]:
    return (
        unicodedata.normalize("NFC", str(path.parent.resolve())).casefold(),
        unicodedata.normalize("NFC", path.name).casefold(),
    )


def _output_is_occupied(candidate: Path, reserved_outputs: set[Path]) -> bool:
    candidates = (
        candidate,
        candidate.with_name(candidate.name + _AUDIOEXPORT_SIDECAR_SUFFIX),
    )
    reserved_keys = {
        _path_key(path)
        for output in reserved_outputs
        for path in (
            output,
            output.with_name(output.name + _AUDIOEXPORT_SIDECAR_SUFFIX),
        )
    }
    if any(
        _path_key(path) in reserved_keys or os.path.lexists(path) for path in candidates
    ):
        return True
    if not candidate.parent.is_dir():
        return False
    candidate_names = {
        unicodedata.normalize("NFC", path.name).casefold() for path in candidates
    }
    return any(
        unicodedata.normalize("NFC", existing.name).casefold() in candidate_names
        for existing in candidate.parent.iterdir()
    )


def _unused_output_path(
    candidate: Path, reserved_outputs: set[Path], identity: str
) -> Path:
    if not _output_is_occupied(candidate, reserved_outputs):
        return candidate
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    for width in (8, 12, 16, 24, 32, 48, 64):
        suffix = f"_{digest[:width]}"
        stem = _fit_output_stem(candidate.stem, suffix)
        alternate = candidate.with_name(f"{stem}{candidate.suffix}")
        if not _output_is_occupied(alternate, reserved_outputs):
            return alternate
    raise OperationConflictError("Cannot reserve a unique narration output path.")


def _default_display_name(
    engine: str | None, target: str | None, voice: str | None
) -> str:
    parts = [value for value in (engine, voice or target) if value]
    return " ".join(parts) if parts else "Additional narration"


def _read_display_name(
    paths: ProjectPaths,
) -> tuple[str | None, str | None, str | None]:
    metadata_path = paths.setup_root / "narration.json"
    try:
        metadata_info = metadata_path.lstat()
    except FileNotFoundError:
        return None, None, None
    except OSError as exc:
        return None, f"Cannot inspect TTSForge narration metadata: {exc}", None
    if not stat.S_ISREG(metadata_info.st_mode):
        return (
            None,
            "Invalid TTSForge narration metadata: expected a regular file.",
            None,
        )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"Invalid TTSForge narration metadata: {exc}", None
    if not isinstance(metadata, dict):
        return None, "Invalid TTSForge narration metadata: expected an object.", None
    display_name = metadata.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip():
        return (
            None,
            "Invalid TTSForge narration metadata: display_name is required.",
            None,
        )
    configuration_identity = metadata.get("configuration_identity")
    if configuration_identity is not None and not isinstance(
        configuration_identity, str
    ):
        return (
            None,
            "Invalid narration metadata: configuration_identity must be text.",
            None,
        )
    return display_name.strip(), None, configuration_identity


def _write_display_name(
    paths: ProjectPaths,
    narration_id: str,
    display_name: str,
    configuration_identity: str,
) -> None:
    metadata_path = paths.setup_root / "narration.json"
    if os.path.lexists(metadata_path):
        raise OperationConflictError(
            "Narration metadata already exists. "
            "The existing metadata was left unchanged."
        )
    payload = (
        json.dumps(
            {
                "schema": "ttsforge-narration-v1",
                "id": narration_id,
                "display_name": display_name,
                "configuration_identity": configuration_identity,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".narration-", suffix=".tmp", dir=paths.setup_root
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_path, metadata_path)
        if os.name != "nt":
            directory_descriptor = os.open(paths.setup_root, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    except FileExistsError as error:
        raise OperationConflictError(
            "Narration metadata already exists. "
            "The existing metadata was left unchanged."
        ) from error
    finally:
        temporary_path.unlink(missing_ok=True)
