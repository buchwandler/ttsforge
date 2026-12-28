"""Human-readable presenters for application-owned audiobook views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from rich.console import Console
from rich.table import Table
from rich.text import Text

from ..application.models import (
    AudiobookRequest,
    BookInspectionView,
    ConversionResultView,
    PreflightView,
    ProjectVariantView,
    RetentionPolicy,
    SpacyModelView,
    WorkflowPlanView,
)
from ..runtime.audiobook_diagnostics import AudiobookDiagnosticReport
from .catalog import (
    CatalogChoiceView,
    EngineChoiceView,
    TargetChoiceView,
    VoiceChoiceView,
)
from .progress import format_elapsed


def _show(value: object | None) -> str:
    return "not set" if value is None else str(value)


def chapter_table(inspection: BookInspectionView) -> Table:
    table = Table("#", "Title", "Characters")
    for chapter in inspection.chapters:
        count = "" if chapter.char_count is None else f"{chapter.char_count:,}"
        table.add_row(str(chapter.number), chapter.title, count)
    return table


def render_source_list(inspection: BookInspectionView, console: Console) -> None:
    console.print(chapter_table(inspection))


def render_source_info(
    inspection: BookInspectionView,
    project: Path,
    saved: AudiobookRequest | None,
    console: Console,
    variants: tuple[ProjectVariantView, ...] = (),
) -> None:
    table = Table("Field", "Value", show_header=False)
    for label, value in (
        ("Title", inspection.title),
        ("Author", inspection.author),
        ("Language", inspection.language),
        ("Chapter count", len(inspection.chapters)),
        ("Source", inspection.source),
        ("Default project", project),
        ("Existing setup", "yes" if saved is not None else "no"),
    ):
        table.add_row(label, _show(value))
    if saved is not None:
        for label, value in (
            ("Saved chapters", saved.chapters),
            ("Saved output", saved.output),
            ("Saved engine", saved.engine),
            ("Saved target", saved.target),
            ("Saved voice", saved.voice),
        ):
            table.add_row(label, _show(value))
    console.print(table)

    if variants:
        console.print("Variants:")
        for variant in variants:
            console.print(f"  {variant.variant_key}")
            if variant.error is not None:
                console.print(f"    error: {variant.error}")
                continue
            console.print(f"    output: {_show(variant.output)}")
            console.print(f"    engine: {_show(variant.engine)}")
            console.print(f"    target: {_show(variant.target)}")
            console.print(f"    voice: {_show(variant.voice)}")


def render_workflow(plan: WorkflowPlanView, console: Console) -> None:
    table = Table("Stage", "Action", "State", "Reason")
    for step in plan.steps:
        table.add_row(step.stage, step.action, step.state, step.reason)
    console.print(table)
    for warning in plan.warnings:
        console.print(f"Warning: {warning}")


def render_preflight(
    preflight: PreflightView,
    console: Console,
    *,
    spacy_model: SpacyModelView | None = None,
) -> None:
    setup = preflight.setup
    request = setup.request
    inspection = setup.preparation.inspection
    table = Table("Setting", "Value", show_header=False)
    table.add_row("Book", request.title or inspection.source.name)
    table.add_row("Author", _show(request.author))
    table.add_row("Project", str(setup.preparation.paths.root))
    if setup.preparation.paths.variant_key is not None:
        table.add_row("Config variant", setup.preparation.paths.variant_key)
    if preflight.workflow.variant is not None:
        table.add_row("Render variant", preflight.workflow.variant)
    table.add_row("Chapters", _show(request.chapters))
    table.add_row("Output", _show(request.output))
    table.add_row("Format", "M4B")
    table.add_row("Audio retention", _retention_label(request.retention_policy))
    table.add_row("Language", _show(request.language))
    table.add_row("Engine", _show(request.engine))
    table.add_row("Target", _show(request.target))
    table.add_row("Voice", _show(request.voice))
    if request.spacy == "off":
        spacy_summary = "off"
    elif request.spacy == "auto":
        spacy_summary = "auto (installed models only)"
    elif spacy_model is not None:
        version = f" {spacy_model.model_version}" if spacy_model.model_version else ""
        spacy_summary = f"{request.spacy}: {spacy_model.model}{version}"
    else:
        spacy_summary = request.spacy or "existing Readio behavior"
    table.add_row("spaCy", spacy_summary)
    table.add_row(
        "Speech profile",
        _show(request.speech_profile) if request.speech_profile else "none",
    )
    table.add_row("Pause timing", request.pause_timing or "fixed")
    console.print(table)
    console.print("Workflow")
    render_workflow(preflight.workflow, console)


def _retention_label(policy: RetentionPolicy) -> str:
    return {
        "final": "Final audiobook only",
        "rendered": "Keep rendered speech",
        "all": "Keep all audio",
    }[policy]


def render_dry_run_summary(policy: RetentionPolicy, console: Console) -> None:
    console.print(
        "Dry run: no rendering, export, cleanup, or preference changes were performed."
    )
    console.print(f"Audio retention: {_retention_label(policy)}")
    if policy == "all":
        console.print("Intermediate audio: retained")
    else:
        console.print("Cleanup estimate unavailable until final output verification.")


def _format_storage_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.2f} TiB"


def render_storage_summary(payload: Mapping[str, object], console: Console) -> None:
    receipt = cast(Mapping[str, object], payload["final_output"])
    storage = cast(Mapping[str, object], payload["storage"])
    console.print(f"Workspace: {payload['workspace']}")
    console.print(f"Variant: {payload['variant']}")
    console.print(f"Chapters: {payload['chapters']}")
    console.print(f"Speech: {payload['speech']}")
    status = "verified" if receipt.get("verified") else "not verified"
    console.print(f"Final output: {receipt.get('output') or 'not recorded'} ({status})")
    console.print(f"Intermediate artifacts: {storage.get('artifact_count', 0)}")
    available_bytes = int(storage.get("reclaimable_bytes", 0) or 0)
    console.print(
        f"Available intermediate storage: ~{_format_storage_bytes(available_bytes)}"
    )
    artifacts = cast(Sequence[Mapping[str, object]], storage.get("artifacts", ()))
    for artifact in artifacts:
        size = artifact.get("size_bytes")
        size_label = (
            _format_storage_bytes(size) if isinstance(size, int) else "size unknown"
        )
        reason = artifact.get("reason")
        suffix = f"; {reason}" if reason else ""
        console.print(
            f"  {artifact.get('owner')} {artifact.get('scope')} "
            f"[{artifact.get('availability')}] {size_label} "
            f"{artifact.get('path')}{suffix}"
        )
    errors = cast(Sequence[str], storage.get("errors", ()))
    for error in errors:
        console.print(f"Warning: {error}")


def render_cleanup_plan(plan: Mapping[str, object], console: Console) -> None:
    receipt = cast(Mapping[str, object], plan["receipt"])
    candidates = cast(Mapping[str, object], plan["candidate_artifact_ids"])
    composed = cast(Sequence[object], candidates.get("audiocompose", ()))
    rendered = cast(Mapping[str, Sequence[object]], candidates.get("voicerender", {}))
    candidate_count = len(composed) + sum(len(ids) for ids in rendered.values())
    console.print(f"Workspace: {plan['workspace']}")
    console.print(f"Variant: {plan['variant']}")
    console.print(f"Chapters: {plan['chapters']}")
    console.print(
        f"Retention: {_retention_label(cast(RetentionPolicy, plan['policy']))}"
    )
    console.print(f"Verified final output: {receipt.get('output')}")
    console.print(f"Candidate artifacts: {candidate_count}")
    estimated = int(plan.get("reclaimable_bytes", 0) or 0)
    console.print(f"Estimated storage: ~{_format_storage_bytes(estimated)}")
    errors = cast(Sequence[str], plan.get("inspection_errors", ()))
    for error in errors:
        console.print(f"Warning: {error}")


def render_cleanup_result(result: Mapping[str, object], console: Console) -> None:
    events = cast(Sequence[Mapping[str, object]], result.get("events", ()))
    removed = sum(event.get("status") == "pruned" for event in events)
    console.print(f"Cleanup status: {result.get('status')}")
    console.print(f"Intermediate artifacts removed: {removed}")
    reclaimed = int(result.get("bytes_unlinked", 0) or 0)
    console.print(f"Storage reclaimed: ~{_format_storage_bytes(reclaimed)}")
    warnings = cast(Sequence[str], result.get("warnings", ()))
    for warning in warnings:
        console.print(f"Warning: {warning}")


def render_completion(
    result: ConversionResultView,
    console: Console,
    *,
    elapsed_seconds: float | None = None,
    configuration_variant: str | None = None,
    retention_policy: RetentionPolicy | None = None,
) -> None:
    if "export" in result.reused_stages:
        console.print("Existing audiobook verified and reused")
    else:
        console.print("Audiobook created successfully")
    if configuration_variant is not None:
        console.print(f"Config variant: {configuration_variant}")
    if result.variant is not None:
        console.print(f"Render variant: {result.variant}")
    console.print(f"Output: {result.output}")
    console.print("Output verification: Passed")
    if elapsed_seconds is not None:
        console.print(f"Elapsed: {format_elapsed(elapsed_seconds)}")
    if result.workspace is not None:
        console.print(f"Workspace: {result.workspace} ({result.workspace_mode})")
    if result.executed_stages:
        console.print(f"Executed: {', '.join(result.executed_stages)}")
    if result.reused_stages:
        console.print(f"Reused: {', '.join(result.reused_stages)}")

    retention = result.retention or {}
    raw_policy = retention.get("policy", retention_policy)
    if raw_policy in {"final", "rendered", "all"}:
        policy = cast(RetentionPolicy, raw_policy)
        console.print(f"Audio retention: {_retention_label(policy)}")
        if policy != "all":
            events = retention.get("events", [])
            outcomes = (
                [event for event in events if isinstance(event, dict)]
                if isinstance(events, (list, tuple))
                else []
            )
            removed = sum(event.get("status") == "pruned" for event in outcomes)
            protected = sum(event.get("status") == "protected" for event in outcomes)
            failed = sum(event.get("status") == "failed" for event in outcomes)
            if retention.get("status") == "skipped":
                console.print("Intermediate audio: cleanup skipped")
            elif removed:
                console.print(f"Intermediate audio: {removed:,} files removed")
            else:
                console.print("Intermediate audio: no eligible files removed")
            bytes_unlinked = retention.get("bytes_unlinked", 0)
            if isinstance(bytes_unlinked, int) and bytes_unlinked > 0:
                console.print(
                    f"Storage reclaimed: ~{_format_storage_bytes(bytes_unlinked)}"
                )
            if protected:
                console.print(f"Protected artifacts: {protected}")
            if failed:
                console.print(f"Cleanup failures: {failed}")
    for warning in result.warnings:
        console.print(f"Warning: {warning}")


def _engine_catalog_row(item: EngineChoiceView) -> tuple[str, list[str], list[str]]:
    line = item.id
    if item.version:
        line += f"  {item.version}"
    tags = []
    if not item.runnable:
        tags.append("not runnable")
    elif not item.installed:
        tags.append("not installed")
    details = [" · ".join(item.features)] if item.features else []
    if item.reason:
        details.append(f"missing dependency: {item.reason}")
    return line, tags, details


def _target_catalog_row(item: TargetChoiceView) -> tuple[str, list[str], list[str]]:
    tags = []
    if item.reference_only:
        tags.append("reference audio required, unsupported")
    elif not item.runtime_available:
        tags.append("runtime unavailable")
    elif item.status and item.status != "ready":
        tags.append(item.status)
    details = []
    if item.languages:
        details.append("/".join(item.languages))
    if item.voice_count:
        details.append(f"{item.voice_count} voices")
    if item.qualities:
        details.append(", ".join(item.qualities))
    if item.sample_rate:
        details.append(f"{item.sample_rate // 1000} kHz")
    if item.default_voice:
        details.append(f"default voice: {item.default_voice}")
    if item.voice_mode:
        details.append(f"voice mode: {item.voice_mode}")
    if item.features:
        details.append(" · ".join(item.features))
    return item.id, tags, details


def _voice_catalog_row(item: VoiceChoiceView) -> tuple[str, list[str], list[str]]:
    tags = ["default"] if item.default else []
    if not item.runtime_available:
        tags.append("runtime unavailable")
    identity = [item.gender if item.gender != "unknown" else "unknown gender"]
    if item.locale and item.locale.casefold() != "unknown":
        identity.append(item.locale)
    if item.language_label:
        identity.append(item.language_label)
    elif item.language and item.language.casefold() != "unknown":
        identity.append(item.language)
    return item.id, tags, [" · ".join(identity)]


def _catalog_row(
    item: CatalogChoiceView,
) -> tuple[str, list[str], list[str]]:
    if isinstance(item, EngineChoiceView):
        return _engine_catalog_row(item)
    if isinstance(item, TargetChoiceView):
        return _target_catalog_row(item)
    return _voice_catalog_row(item)


def render_catalog(
    title: str,
    items: Sequence[CatalogChoiceView],
    console: Console,
) -> None:
    console.print(f"{title} ({len(items)})")
    if not items:
        console.print("No matching items.")
        return

    for index, item in enumerate(items, 1):
        primary, tags, details = _catalog_row(item)
        styled = Text(f"  {index}. {primary}")
        if tags:
            styled.append("  " + "  ".join(f"[{tag}]" for tag in tags), style="dim")
        console.print(styled)
        for detail in details:
            console.print(Text(f"     {detail}"))


def render_audiobook_doctor(
    report: AudiobookDiagnosticReport, console: Console
) -> None:
    console.print("Audiobook readiness")
    inspection = "ready" if report.inspection_ready else "not ready"
    readiness = report.render_prerequisites.replace("_", " ")
    console.print(f"EPUB inspection prerequisites: {inspection}")
    console.print(f"Render prerequisites: {readiness}")
    console.print("Synthesis verification: not performed.")

    groups = (
        (
            "Required checks",
            {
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
            },
        ),
        ("Optional observations", {"tool-uv", "spacy", "accelerator"}),
    )
    for heading, check_ids in groups:
        group_checks = [item for item in report.checks if item.id in check_ids]
        if not group_checks:
            continue
        console.print(heading)
        for item in group_checks:
            console.print(f"  {item.status}: {item.message}")
            if item.remediation:
                console.print(f"    Remediation: {item.remediation}")

    if report.render_prerequisites == "ready":
        console.print(
            "Prerequisites appear ready, but synthesis has not been verified."
        )
    else:
        console.print("Follow the remediation above and rerun `ttsforge doctor`.")
