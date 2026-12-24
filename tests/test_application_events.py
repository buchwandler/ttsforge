from __future__ import annotations

import json
import subprocess
import sys

from ttsforge.application.events import ApplicationEvent, ProgressState


def test_normalized_workflow_event_serializes_and_reduces() -> None:
    event = ApplicationEvent(
        stage="render",
        kind="stage.progress",
        message="Rendering chapter",
        package="voicerender",
        selector="chapter-1",
        current=2,
        total=4,
        elapsed_seconds=1.5,
        details={"attempt": 1},
    )
    state = ProgressState()
    state.reduce(event)

    payload = json.loads(json.dumps(event.to_dict()))
    assert payload["stage"] == "render"
    assert payload["package"] == "voicerender"
    assert payload["selector"] == "chapter-1"
    assert payload["current"] == 2
    assert state.current == 2
    assert state.total == 4
    assert state.completed is False


def test_stage_completion_updates_progress_state() -> None:
    state = ProgressState()
    state.reduce(
        ApplicationEvent(
            stage="export",
            kind="stage.completed",
            message="M4B written",
            current=1,
            total=1,
        )
    )

    assert state.stage == "export"
    assert state.message == "M4B written"
    assert state.completed is True


def test_application_import_does_not_load_frontend_or_readio_dependencies() -> None:
    script = """
import sys
import ttsforge.application

forbidden = {"rich", "typer", "readio", "PySide6", "PyQt6", "tkinter"}
loaded = {name.partition(".")[0] for name in sys.modules}
assert not loaded.intersection(forbidden)
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_progress_state_preserves_sparse_counters_and_resets() -> None:
    state = ProgressState()
    state.reduce(
        ApplicationEvent(stage="render", kind="stage.progress", current=25, total=100)
    )
    state.reduce(ApplicationEvent(stage="render", kind="segment_started"))
    assert (state.current, state.total) == (25, 100)

    state.reduce(ApplicationEvent(stage="render", kind="stage.started"))
    assert (state.current, state.total) == (None, None)
    state.reduce(
        ApplicationEvent(stage="render", kind="stage.progress", current=30, total=100)
    )
    state.reduce(ApplicationEvent(stage="compose", kind="stage.started"))
    assert (state.current, state.total) == (None, None)


def test_progress_state_rejects_invalid_counter_pairs() -> None:
    for current, total in (
        (-1, 100),
        (101, 100),
        (1, 0),
        (True, 100),
        (1, False),
        ("1", 100),
    ):
        state = ProgressState()
        state.reduce(
            ApplicationEvent(
                stage="render",
                kind="stage.progress",
                current=25,
                total=100,
            )
        )
        state.reduce(
            ApplicationEvent(
                stage="render",
                kind="stage.progress",
                current=current,  # type: ignore[arg-type]
                total=total,  # type: ignore[arg-type]
            )
        )
        assert (state.current, state.total) == (None, None)


def test_completion_total_and_failure_message_remain_terminal() -> None:
    state = ProgressState()
    state.reduce(ApplicationEvent(stage="render", kind="stage.completed", total=266))
    assert (state.current, state.total) == (266, 266)
    assert state.completed is True

    state.reduce(
        ApplicationEvent(
            stage="render",
            kind="segment_failed",
            message="render",
            details={
                "status": "failed",
                "error_message": "Engine returned invalid audio.",
            },
        )
    )
    assert state.failed is True
    assert state.message == "Engine returned invalid audio."
    state.reduce(
        ApplicationEvent(stage="render", kind="stage.progress", message="render")
    )
    assert state.failed is True
    assert state.message == "Engine returned invalid audio."

    state.reduce(ApplicationEvent(stage="compose", kind="stage.started"))
    assert state.failed is False
