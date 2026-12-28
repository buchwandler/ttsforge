from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

import ttsforge.application.narrations as narration_module
from ttsforge.application import (
    AudiobookApplicationService,
    AudiobookRequest,
    BookChapterView,
    BookInspectionView,
    ConversionCoordinator,
    InputValidationError,
    NarrationApplicationService,
    OperationConflictError,
    ProjectPaths,
    PronunciationSelection,
    WorkflowPlanView,
    WorkflowStepView,
)
from ttsforge.application.catalog import TargetChoiceView, VoiceChoiceView
from ttsforge.application.narrations import (
    _fit_output_stem,
    _safe_filename_token,
    _unused_output_path,
)


class FakeJobManager:
    def submit(self, request, overrides, *, narration_id=None):
        from types import SimpleNamespace

        pytest.importorskip("ttsforge_server")
        from ttsforge.server.jobs import JobState

        return SimpleNamespace(id="narration-job", state=JobState.QUEUED)

    def shutdown(self) -> None:
        pass


class FakeBackend:
    def __init__(self) -> None:
        self.setups: dict[Path, AudiobookRequest] = {}

    def inspect_source(self, source: Path) -> BookInspectionView:
        return BookInspectionView(
            source=source,
            kind="book",
            title="Book title",
            author="Author name",
            language="en-US",
            chapters=(BookChapterView(1, "Opening"),),
        )

    def load_setup(self, paths: ProjectPaths) -> AudiobookRequest:
        return self.setups[paths.intent]

    def save_setup(self, paths: ProjectPaths, request: AudiobookRequest) -> None:
        paths.setup_root.mkdir(parents=True, exist_ok=True)
        paths.intent.touch()
        paths.profile.touch()
        self.setups[paths.intent] = request

    def request_from_intent(
        self, paths: ProjectPaths, request: AudiobookRequest
    ) -> object:
        return paths, request

    def inspect(self, request: object) -> WorkflowPlanView:
        paths, selected = request  # type: ignore[misc]
        return WorkflowPlanView(
            source=selected.source,
            workspace=paths.bundle,
            workspace_mode="bundle",
            output=selected.output,
            steps=(),
        )


class FakeCatalog:
    def __init__(
        self, *, lexicons_supported: bool = True, g2lex_valid: bool = True
    ) -> None:
        self.lexicons_supported = lexicons_supported
        self.g2lex_valid = g2lex_valid

    def targets(self, **kwargs) -> tuple[TargetChoiceView, ...]:
        return (
            TargetChoiceView(
                id="target-a",
                languages=("en-US",),
                status="ready",
                runtime_available=True,
                default_voice="voice-a",
                voice_count=2,
                qualities=(),
                voice_mode="named",
                sample_rate=24000,
                features=("lexicons",) if self.lexicons_supported else (),
                reference_only=False,
            ),
        )

    def engines(self) -> tuple[object, ...]:
        return ()

    def voices(self, **kwargs) -> tuple[VoiceChoiceView, ...]:
        return tuple(
            VoiceChoiceView(
                id=voice,
                language="en-US",
                locale="en-US",
                language_label="English",
                gender="unknown",
                default=voice == "voice-a",
                runtime_available=True,
            )
            for voice in ("voice-a", "voice-b", "voice-c")
        )

    def inspect_lexicon(self, selector: str, **kwargs) -> dict[str, object]:
        return {"selector": selector, "model_support": "known"}

    def inspect_lexicon_file(self, path: Path, *, engine: str) -> dict[str, object]:
        return {
            "path": path,
            "engine": engine,
            "valid": self.g2lex_valid,
            "compatible": True,
            "reason": None if self.g2lex_valid else "file not found",
            "sha256": "new-digest",
        }


def _services(tmp_path: Path):
    source = tmp_path / "Book.epub"
    source.touch()
    project = ProjectPaths.for_source(source)
    primary = AudiobookRequest(
        source=source,
        project=project.root,
        output=tmp_path / "Book.m4b",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
    )
    backend = FakeBackend()
    backend.save_setup(project, primary)
    audiobook = AudiobookApplicationService(backend)
    narrations = NarrationApplicationService(audiobook, FakeCatalog())
    return project, backend, audiobook, narrations


def test_create_persists_display_name_and_uses_it_for_output(tmp_path: Path) -> None:
    project, backend, _, narrations = _services(tmp_path)

    created = narrations.create(
        project,
        display_name="Kokoro Heart",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    assert created.display_name == "Kokoro Heart"
    assert created.primary is False
    assert created.output == tmp_path / "Book_engine-a_voice-b.m4b"
    variant_paths = ProjectPaths.for_variant(project.root, created.id)
    assert variant_paths.intent.is_file()
    assert variant_paths.profile.is_file()
    assert (variant_paths.setup_root / "narration.json").is_file()
    assert backend.setups[project.intent].voice == "voice-a"
    assert narrations.get(project, created.id).display_name == "Kokoro Heart"


def test_narration_metadata_records_full_canonical_identity(tmp_path: Path) -> None:
    project, _, _, narrations = _services(tmp_path)
    created = narrations.create(
        project,
        display_name="Custom label",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    metadata_path = (
        ProjectPaths.for_variant(project.root, created.id).setup_root / "narration.json"
    )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    identity = json.loads(metadata["configuration_identity"])

    assert metadata["schema"] == "ttsforge-narration-v1"
    assert metadata["id"] == created.id
    assert metadata["display_name"] == "Custom label"
    assert identity["engine"] == "engine-a"
    assert identity["target"] == "target-a"
    assert identity["voice"] == "voice-b"


def test_output_name_tokens_are_safe_normalized_and_bounded() -> None:
    assert _safe_filename_token("CON") == "_CON"
    assert _safe_filename_token("bad/name? ") == "bad-name"
    assert _safe_filename_token(" é  Book ") == "é Book"

    stem = _fit_output_stem("é" * 500)
    assert len(f"{stem}.m4b.audioexport.json".encode()) <= 220


def test_output_collision_extends_short_hash(tmp_path: Path) -> None:
    identity = "canonical narration configuration"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    candidate = tmp_path / "Book_engine_voice.m4b"
    short_collision = tmp_path / f"Book_engine_voice_{digest[:8]}.m4b"
    expected = tmp_path / f"Book_engine_voice_{digest[:12]}.m4b"
    candidate.write_bytes(b"orphan output")
    short_collision.write_bytes(b"orphan short hash")

    output = _unused_output_path(candidate, set(), identity)

    assert output == expected
    assert candidate.read_bytes() == b"orphan output"
    assert short_collision.read_bytes() == b"orphan short hash"


@pytest.mark.parametrize("occupied_kind", ["output", "sidecar"])
def test_auto_output_avoids_existing_casefolded_output_and_sidecar(
    tmp_path: Path, occupied_kind: str
) -> None:
    project, _, _, narrations = _services(tmp_path)
    candidate = tmp_path / "Book_engine-a_voice-b.m4b"
    occupied = (
        tmp_path / candidate.name.upper()
        if occupied_kind == "output"
        else Path(f"{candidate}.audioexport.json")
    )
    occupied.write_bytes(b"unrelated user data")

    created = narrations.create(
        project,
        display_name="Narration",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    assert created.output != candidate
    assert occupied.read_bytes() == b"unrelated user data"


def test_auto_output_does_not_follow_or_replace_symlink(tmp_path: Path) -> None:
    project, _, _, narrations = _services(tmp_path)
    candidate = tmp_path / "Book_engine-a_voice-b.m4b"
    target = tmp_path / "unrelated.m4b"
    target.write_bytes(b"user audiobook")
    try:
        candidate.symlink_to(target)
    except OSError as error:
        pytest.skip(f"symlinks are unavailable: {error}")

    created = narrations.create(
        project,
        display_name="Narration",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    assert created.output != candidate
    assert candidate.is_symlink()
    assert target.read_bytes() == b"user audiobook"


def test_explicit_output_collision_preserves_existing_file(tmp_path: Path) -> None:
    project, _, _, narrations = _services(tmp_path)
    output = tmp_path / "user-selected.m4b"
    output.write_bytes(b"existing audiobook")

    with pytest.raises(InputValidationError, match="already exists or is reserved"):
        narrations.create(
            project,
            display_name="Narration",
            engine="engine-a",
            target="target-a",
            voice="voice-b",
            output=output,
        )

    assert output.read_bytes() == b"existing audiobook"


def test_same_voice_with_different_speed_gets_separate_identity_and_output(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    first = narrations.create(
        project,
        display_name="First speed",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        speed=1.0,
    )
    second = narrations.create(
        project,
        baseline_id=first.id,
        display_name="Second speed",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        speed=1.2,
    )

    assert first.id != second.id
    assert first.output != second.output
    assert second.output is not None
    assert second.output.name.startswith("Book_engine-a_voice-b_")


def test_concurrent_identical_creation_commits_one_variant(tmp_path: Path) -> None:
    project, _, _, narrations = _services(tmp_path)

    def create() -> str:
        return narrations.create(
            project,
            display_name="Same narration",
            engine="engine-a",
            target="target-a",
            voice="voice-b",
        ).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = tuple(pool.map(lambda _: create(), range(2)))

    variant_dirs = [
        path for path in (project.root / "variants").iterdir() if path.is_dir()
    ]
    assert ids[0] == ids[1]
    assert len(variant_dirs) == 1


def test_changed_speech_profile_requires_explicit_selection_or_recovery(
    tmp_path: Path,
) -> None:
    project, backend, _, narrations = _services(tmp_path)
    profile = tmp_path / "speech-profile.toml"
    profile.write_text("original profile", encoding="utf-8")
    backend.setups[project.intent] = replace(
        backend.setups[project.intent], speech_profile=profile
    )
    first = narrations.create(
        project,
        display_name="Original profile",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    profile.write_text("changed profile", encoding="utf-8")

    view = narrations.get(project, first.id)
    assert view.error is not None
    assert "speech-profile contents changed" in view.error
    with pytest.raises(
        OperationConflictError, match="Explicitly select --speech-profile"
    ):
        narrations.create(
            project,
            baseline_id=first.id,
            display_name="Must choose profile",
            engine="engine-a",
            target="target-a",
            voice="voice-c",
        )

    recovered_profile = tmp_path / "recovered-profile.toml"
    recovered_profile.write_text("original profile", encoding="utf-8")
    recovered = narrations.create(
        project,
        baseline_id=first.id,
        display_name="Recovered profile",
        engine="engine-a",
        target="target-a",
        voice="voice-c",
        speech_profile=recovered_profile,
    )

    assert recovered.id != first.id
    recovered_setup = backend.setups[
        ProjectPaths.for_variant(project.root, recovered.id).intent
    ]
    assert recovered_setup.speech_profile == recovered_profile


def test_variant_identity_collision_extends_internal_digest_without_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _, _, narrations = _services(tmp_path)

    def colliding_key(request, *, digest_length: int = 8) -> str:
        return (
            "forced-collision"
            if digest_length == 8
            else f"forced-collision-{digest_length}"
        )

    monkeypatch.setattr(narration_module, "_configuration_variant_key", colliding_key)
    first = narrations.create(
        project,
        display_name="First voice",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    first_paths = ProjectPaths.for_variant(project.root, first.id)
    first_paths.intent.write_bytes(b"first intent")
    first_paths.profile.write_bytes(b"first profile")
    assert first.output is not None
    first.output.write_bytes(b"first audiobook")

    second = narrations.create(
        project,
        baseline_id=first.id,
        display_name="Second voice",
        engine="engine-a",
        target="target-a",
        voice="voice-c",
    )

    assert first.id == "forced-collision"
    assert second.id == "forced-collision-12"
    assert first_paths.intent.read_bytes() == b"first intent"
    assert first_paths.profile.read_bytes() == b"first profile"
    assert first.output.read_bytes() == b"first audiobook"


def test_narration_pronunciation_is_isolated_and_part_of_variant_identity(
    tmp_path: Path,
) -> None:
    project, backend, _, narrations = _services(tmp_path)
    selection = PronunciationSelection(
        lexicons=("lexhint", "local-example"),
        lexicon_data_policy="installed-only",
    )

    created = narrations.create(
        project,
        display_name="Custom pronunciation",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        pronunciation=selection,
    )

    other = narrations.create(
        project,
        baseline_id=created.id,
        display_name="Custom pronunciation",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        pronunciation=PronunciationSelection(lexicons=()),
    )

    variant = ProjectPaths.for_variant(project.root, created.id)
    assert backend.setups[project.intent].pronunciation.specified is False
    assert backend.setups[variant.intent].pronunciation == selection
    assert other.id != created.id


def test_changed_pinned_g2lex_file_requires_explicit_repin(tmp_path: Path) -> None:
    project, _, _, narrations = _services(tmp_path)
    request = AudiobookRequest(
        source=project.root / "Book.epub",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        pronunciation=PronunciationSelection(
            g2lex_files=(
                {
                    "path": tmp_path / "dictionary.g2lex",
                    "sha256": "old-digest",
                },
            ),
        ),
    )

    with pytest.raises(InputValidationError, match="Explicitly repin"):
        narrations.validate_selection(request)


def test_pronunciation_requires_advertised_capability(tmp_path: Path) -> None:
    project, _, audiobook, _ = _services(tmp_path)
    narrations = NarrationApplicationService(
        audiobook, FakeCatalog(lexicons_supported=False)
    )
    request = AudiobookRequest(
        source=project.root / "Book.epub",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        pronunciation=PronunciationSelection(lexicons=("lexhint",)),
    )

    with pytest.raises(InputValidationError, match="does not advertise"):
        narrations.validate_selection(request)


def test_missing_g2lex_file_is_reported_without_repinning(tmp_path: Path) -> None:
    project, _, audiobook, _ = _services(tmp_path)
    narrations = NarrationApplicationService(audiobook, FakeCatalog(g2lex_valid=False))
    request = AudiobookRequest(
        source=project.root / "Book.epub",
        language="en-US",
        engine="engine-a",
        target="target-a",
        voice="voice-a",
        pronunciation=PronunciationSelection(g2lex_files=(tmp_path / "missing.g2lex",)),
    )

    with pytest.raises(InputValidationError, match="file not found"):
        narrations.validate_selection(request)


def test_profile_path_resolves_primary_and_additional_narrations(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    alternate = narrations.create(
        project,
        display_name="Kokoro Heart",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    assert narrations.profile_path(project, "primary") == project.profile
    assert (
        narrations.profile_path(project, alternate.id)
        == ProjectPaths.for_variant(project.root, alternate.id).profile
    )


def test_display_name_collisions_get_distinct_outputs_and_render_uses_saved_setup(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    first = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    second = narrations.create(
        project,
        baseline_id=first.id,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-c",
    )

    assert first.output == tmp_path / "Book_engine-a_voice-b.m4b"
    assert second.output == tmp_path / "Book_engine-a_voice-c.m4b"
    request, overrides = narrations.request_for_render(project, first.id)
    assert request.new_variant
    assert request.voice == "voice-b"
    assert overrides.includes("output")


def test_prepare_render_keeps_variant_scope_and_export_controls(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    variant = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    preparation = narrations.prepare_render(
        project, variant.id, rebuild_from="export", replace_output=True
    )

    assert preparation.paths == ProjectPaths.for_variant(project.root, variant.id)
    assert preparation.request.new_variant is False
    assert preparation.request.voice == "voice-b"
    assert preparation.request.rebuild_from == "export"
    assert preparation.request.replace_output is True
    with pytest.raises(InputValidationError, match="shared convert or compile"):
        narrations.prepare_render(project, variant.id, rebuild_from="compile")


def test_duplicate_narration_creation_preserves_existing_setup_and_output(
    tmp_path: Path,
) -> None:
    project, backend, _, narrations = _services(tmp_path)
    original = narrations.create(
        project,
        display_name="First label",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    original_paths = ProjectPaths.for_variant(project.root, original.id)
    assert original.output is not None
    original.output.write_bytes(b"existing audiobook")
    original_profile = original_paths.profile.read_bytes()
    original_intent = original_paths.intent.read_bytes()

    duplicate = narrations.create(
        project,
        display_name="Replacement label must not win",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        baseline_id=original.id,
    )

    assert duplicate.id == original.id
    assert duplicate.display_name == "First label"
    assert duplicate.output == original.output
    assert original.output.read_bytes() == b"existing audiobook"
    assert original_paths.profile.read_bytes() == original_profile
    assert original_paths.intent.read_bytes() == original_intent
    assert backend.setups[original_paths.intent].voice == "voice-b"


def test_voice_only_variant_inherits_compatible_synthesis_options(
    tmp_path: Path,
) -> None:
    project, backend, _, narrations = _services(tmp_path)
    pronunciation = PronunciationSelection(
        lexicons=("lexhint",), lexicon_data_policy="installed-only"
    )
    baseline = narrations.create(
        project,
        display_name="Baseline narration",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
        engine_options={"sample": "value"},
        pronunciation=pronunciation,
        speed=1.25,
    )

    variant = narrations.create(
        project,
        display_name="Another voice",
        engine="engine-a",
        target="target-a",
        voice="voice-c",
        baseline_id=baseline.id,
    )
    saved = backend.setups[ProjectPaths.for_variant(project.root, variant.id).intent]

    assert saved.engine_options == {"sample": "value"}
    assert saved.pronunciation == pronunciation
    assert saved.speed == 1.25


def test_narration_creation_requires_baseline_when_project_has_multiple(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    first = narrations.create(
        project,
        display_name="First",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )

    with pytest.raises(InputValidationError, match="Choose a baseline.*primary"):
        narrations.create(
            project,
            display_name="Second",
            engine="engine-a",
            target="target-a",
            voice="voice-c",
        )
    second = narrations.create(
        project,
        display_name="Second",
        engine="engine-a",
        target="target-a",
        voice="voice-c",
        baseline_id=first.id,
    )
    assert second.voice == "voice-c"


def test_delete_removes_only_additional_setup_and_protects_primary(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    created = narrations.create(
        project,
        display_name="Kokoro",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    assert created.output is not None
    created.output.touch()

    narrations.delete(project, created.id)

    assert created.output.is_file()
    assert not ProjectPaths.for_variant(project.root, created.id).setup_root.exists()
    with pytest.raises(
        OperationConflictError, match="primary narration cannot be deleted"
    ):
        narrations.delete(project, "primary")
    with pytest.raises(InputValidationError, match="project-local"):
        narrations.get(project, "../outside")


def test_studio_narration_routes_create_list_preflight_job_and_delete(
    tmp_path: Path,
) -> None:
    pytest.importorskip("fastapi")
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    pytest.importorskip("ttsforge_server")
    from ttsforge.server.app import create_app

    project, _, audiobook, _ = _services(tmp_path)
    catalog = FakeCatalog()
    app = create_app(
        token="test-token",
        state_dir=tmp_path / "state",
        services=SimpleNamespace(
            audiobook=audiobook,
            catalog=catalog,
            conversion=ConversionCoordinator(audiobook, catalog),
        ),
        job_manager=FakeJobManager(),
    )
    headers = {"Authorization": "Bearer test-token"}
    base_url = "/api/v1/projects/narrations"

    with TestClient(app) as client:
        created = client.post(
            base_url,
            headers=headers,
            json={
                "project": str(project.root),
                "display_name": "Kokoro Heart",
                "engine": "engine-a",
                "target": "target-a",
                "voice": "voice-b",
            },
        )
        narration_id = created.json()["id"]
        listed = client.get(
            base_url, params={"project": str(project.root)}, headers=headers
        )
        preflight = client.post(
            f"{base_url}/{narration_id}/preflight",
            params={"project": str(project.root)},
            headers=headers,
        )
        job = client.post(
            f"{base_url}/{narration_id}/jobs",
            params={"project": str(project.root)},
            headers=headers,
        )
        deleted = client.delete(
            f"{base_url}/{narration_id}",
            params={"project": str(project.root)},
            headers=headers,
        )

    assert created.status_code == 201
    assert created.json()["display_name"] == "Kokoro Heart"
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["narrations"]] == [
        "primary",
        narration_id,
    ]
    assert preflight.status_code == 200
    assert preflight.json()["request"]["voice"] == "voice-b"
    assert job.status_code == 202
    assert job.json() == {"id": "narration-job", "state": "queued"}
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}


def test_workflow_summary_uses_export_state_and_reports_staleness() -> None:
    workflow = WorkflowPlanView(
        source=Path("book.epub"),
        workspace=Path("book.ssmd-bundle"),
        workspace_mode="bundle",
        output=Path("book.m4b"),
        steps=(
            WorkflowStepView(
                stage="render",
                package="voicerender",
                action="reuse",
                selector=None,
                reason="verified",
                state="complete",
            ),
            WorkflowStepView(
                stage="export",
                package="audioexport",
                action="reuse",
                selector=None,
                reason="verified",
                state="complete",
            ),
        ),
    )
    assert NarrationApplicationService._workflow_summary(workflow) == ("complete", True)

    stale = WorkflowPlanView(
        source=workflow.source,
        workspace=workflow.workspace,
        workspace_mode=workflow.workspace_mode,
        output=workflow.output,
        steps=(
            WorkflowStepView(
                stage="export",
                package="audioexport",
                action="execute",
                selector=None,
                reason="source changed",
                state="stale",
            ),
        ),
    )
    assert NarrationApplicationService._workflow_summary(stale) == ("stale", False)


def test_narration_inventory_keeps_valid_variants_when_root_or_metadata_is_unsafe(
    tmp_path: Path,
) -> None:
    project, _, _, narrations = _services(tmp_path)
    created = narrations.create(
        project,
        display_name="Secondary voice",
        engine="engine-a",
        target="target-a",
        voice="voice-b",
    )
    variant_paths = ProjectPaths.for_variant(project.root, created.id)
    outside_metadata = tmp_path / "outside-narration.json"
    outside_metadata.write_text(
        '{"id":"outside","display_name":"Outside"}', encoding="utf-8"
    )
    (variant_paths.setup_root / "narration.json").unlink()
    (variant_paths.setup_root / "narration.json").symlink_to(outside_metadata)
    (project.root / "narrator.renderprofile.toml").unlink()
    outside_variant = tmp_path / "outside-variant"
    outside_variant.mkdir()
    (project.root / "variants" / "linked-outside").symlink_to(
        outside_variant, target_is_directory=True
    )

    listed = narrations.list(project)

    assert [item.id for item in listed] == ["primary", created.id]
    assert listed[0].error is not None
    assert listed[1].error == (
        "Invalid TTSForge narration metadata: expected a regular file."
    )
    assert listed[1].display_name != "Outside"
