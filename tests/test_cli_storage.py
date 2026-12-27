from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from ttsforge.application.models import AudiobookRequest
from ttsforge.application.retention import load_retention_preference
from ttsforge.cli.interaction import InteractionMode

cli_app = import_module("ttsforge.cli.app")


class _Plan:
    def __init__(self, candidate_count: int, policy: str) -> None:
        self.candidate_count = candidate_count
        self.policy = policy

    def to_dict(self) -> dict[str, object]:
        compose_ids = ["compose-1"] if self.candidate_count else []
        render_ids = {"chapter-0001": ["render-1"]} if self.candidate_count else {}
        return {
            "workspace": "/projects/book.ssmd-bundle",
            "variant": "narrator",
            "chapters": "1",
            "policy": self.policy,
            "receipt": {
                "verified": True,
                "output": "/projects/book.m4b",
            },
            "candidate_artifact_ids": {
                "audiocompose": compose_ids,
                "voicerender": render_ids,
            },
            "reclaimable_bytes": 1024 if self.candidate_count else 0,
            "inspection_errors": [],
        }


class _Backend:
    def __init__(self) -> None:
        self.available_candidates = 1
        self.execute_calls = 0
        self.inspect_paths: list[object] = []
        self.plan_policies: list[str] = []

    def inspect_audio_storage(
        self, paths: object, _request: AudiobookRequest
    ) -> dict[str, object]:
        self.inspect_paths.append(paths)
        return {
            "workspace": "/projects/book.ssmd-bundle",
            "variant": "narrator",
            "chapters": "1",
            "speech": "all",
            "final_output": {
                "verified": True,
                "output": "/projects/book.m4b",
            },
            "storage": {
                "artifact_count": 1,
                "reclaimable_bytes": 1024,
                "artifacts": [
                    {
                        "owner": "audiocompose",
                        "scope": "chapter-0001",
                        "path": "/projects/audiocompose/part.wav",
                        "availability": "available",
                        "size_bytes": 1024,
                        "reason": None,
                    }
                ],
                "errors": [],
            },
        }

    def plan_audio_cleanup(
        self, _paths: object, _request: AudiobookRequest, policy: str
    ) -> _Plan:
        self.plan_policies.append(policy)
        return _Plan(self.available_candidates, policy)

    def execute_audio_cleanup(self, plan: _Plan) -> SimpleNamespace:
        self.execute_calls += 1
        if plan.candidate_count:
            self.available_candidates = 0
            return SimpleNamespace(
                to_dict=lambda: {
                    "policy": plan.policy,
                    "status": "completed",
                    "bytes_unlinked": 1024,
                    "events": [{"status": "pruned", "bytes_unlinked": 1024}],
                    "warnings": [],
                }
            )
        return SimpleNamespace(
            to_dict=lambda: {
                "policy": plan.policy,
                "status": "skipped",
                "bytes_unlinked": 0,
                "events": [],
                "warnings": [
                    "No verified available intermediate artifacts were found."
                ],
            }
        )


def _install(
    monkeypatch, root: Path, *, variants: tuple[str, ...] = ("narrator-a",)
) -> _Backend:
    backend = _Backend()
    service = SimpleNamespace(
        load_saved_setup=lambda _paths: AudiobookRequest(
            source=root / "book.epub",
            output=root / "book.m4b",
        ),
        list_variants=lambda _paths: tuple(
            SimpleNamespace(variant_key=key, error=None) for key in variants
        ),
    )
    monkeypatch.setattr(cli_app, "_service", lambda: (backend, service))
    return backend


def test_storage_inspects_selected_narration_without_mutation(
    monkeypatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)

    result = CliRunner().invoke(
        cli_app.app,
        ["storage", str(root), "--narration", "narrator-a"],
        color=False,
    )

    assert result.exit_code == 0, result.output
    assert "Final output: /projects/book.m4b (verified)" in result.output
    assert "audiocompose chapter-0001 [available] 1.00 KiB" in result.output
    assert backend.inspect_paths[0].variant_key == "narrator-a"
    assert load_retention_preference(root) is None


def test_storage_and_clean_reject_nonlocal_narration_ids(
    monkeypatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)
    runner = CliRunner()

    for command in ("storage", "clean"):
        result = runner.invoke(
            cli_app.app,
            [command, str(root), "--narration", "../outside"],
            color=False,
        )
        assert result.exit_code == 2, result.output
        assert "project-local identifier" in result.output

    assert backend.inspect_paths == []
    assert backend.plan_policies == []
    assert backend.execute_calls == 0


def test_clean_rejects_symlinked_narration_setup(monkeypatch, tmp_path: Path) -> None:
    root = tmp_path / "project"
    variants = root / "variants"
    outside = tmp_path / "outside"
    variants.mkdir(parents=True)
    outside.mkdir()
    (variants / "narrator-a").symlink_to(outside, target_is_directory=True)
    backend = _install(monkeypatch, root)

    result = CliRunner().invoke(
        cli_app.app,
        [
            "clean",
            str(root),
            "--narration",
            "narrator-a",
            "--keep-audio",
            "final",
            "--yes",
        ],
        color=False,
    )

    assert result.exit_code == 2, result.output
    assert "symlinked setup path" in result.output
    assert backend.plan_policies == []
    assert backend.execute_calls == 0


def test_clean_dry_run_shows_scoped_plan_without_execution_or_preference_change(
    monkeypatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)

    result = CliRunner().invoke(
        cli_app.app,
        ["clean", str(root), "--keep-audio", "final", "--dry-run", "--json"],
        color=False,
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["dry_run"] is True
    assert payload["plan"]["candidate_artifact_ids"]["audiocompose"] == ["compose-1"]
    assert payload["plan"]["receipt"]["verified"] is True
    assert backend.execute_calls == 0
    assert load_retention_preference(root) is None


def test_clean_defaults_to_keep_all_when_no_policy_is_saved(
    monkeypatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)

    result = CliRunner().invoke(
        cli_app.app,
        ["clean", str(root), "--json"],
        color=False,
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["policy"] == "all"
    assert payload["cleaned"] is False
    assert backend.plan_policies == []
    assert backend.execute_calls == 0
    assert load_retention_preference(root) is None


def test_clean_confirmation_defaults_to_no(monkeypatch, tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)
    confirmations: list[bool] = []
    monkeypatch.setattr(
        cli_app,
        "resolve_interaction_mode",
        lambda **_kwargs: InteractionMode(True, False, False, True),
    )
    monkeypatch.setattr(
        cli_app.typer,
        "confirm",
        lambda _message, *, default: confirmations.append(default) or False,
    )

    result = CliRunner().invoke(
        cli_app.app,
        ["clean", str(root), "--keep-audio", "final"],
        color=False,
    )

    assert result.exit_code == 0, result.output
    assert confirmations == [False]
    assert backend.execute_calls == 0
    assert "No files were removed" in result.output
    assert load_retention_preference(root) is None


def test_repeated_manual_cleanup_is_idempotent_and_does_not_save_policy(
    monkeypatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    backend = _install(monkeypatch, root)
    runner = CliRunner()

    first = runner.invoke(
        cli_app.app,
        ["clean", str(root), "--keep-audio", "rendered", "--yes"],
        color=False,
    )
    second = runner.invoke(
        cli_app.app,
        ["clean", str(root), "--keep-audio", "rendered", "--json"],
        color=False,
    )

    assert first.exit_code == 0, first.output
    assert "Storage reclaimed: ~1.00 KiB" in first.output
    assert second.exit_code == 0, second.output
    assert json.loads(second.output)["result"]["bytes_unlinked"] == 0
    assert backend.execute_calls == 2
    assert backend.plan_policies == ["rendered", "rendered"]
    assert load_retention_preference(root) is None
