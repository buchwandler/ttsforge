from __future__ import annotations

import json
from pathlib import Path

import pytest

from ttsforge.application.retention import (
    load_retention_preference,
    save_retention_preference,
)


def test_retention_preference_is_saved_and_loaded_atomically(tmp_path: Path) -> None:
    project = tmp_path / "book.ttsforge"

    path = save_retention_preference(project, "rendered")

    assert path == project / "audio-retention.json"
    assert load_retention_preference(project) == "rendered"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "schema": "ttsforge-audio-retention-v1",
        "policy": "rendered",
    }
    assert tuple(project.iterdir()) == (path,)


def test_failed_atomic_replace_preserves_previous_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "book.ttsforge"
    save_retention_preference(project, "rendered")

    def fail_replace(source: Path, destination: Path) -> None:
        del source, destination
        raise OSError("replace failed")

    monkeypatch.setattr("ttsforge.application.retention.os.replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        save_retention_preference(project, "final")

    assert load_retention_preference(project) == "rendered"
    assert tuple(project.glob(".audio-retention.json.*.tmp")) == ()


def test_invalid_preference_is_not_overwritten(tmp_path: Path) -> None:
    project = tmp_path / "book.ttsforge"
    project.mkdir()
    path = project / "audio-retention.json"
    path.write_text('{"policy": "final"}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported schema"):
        save_retention_preference(project, "all")

    assert path.read_text(encoding="utf-8") == '{"policy": "final"}\n'
