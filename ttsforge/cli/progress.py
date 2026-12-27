"""Rich progress renderers for normalized Readio workflow events."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TextColumn,
    TimeRemainingColumn,
)
from rich.table import Column
from rich.text import Text

from ..application.events import ApplicationEvent, ProgressState
from ..application.models import BookChapterView, WorkflowPlanView
from ..chapter_selection import parse_chapter_selection

ReadioProgressState = ProgressState

_STAGE_LABELS = {
    "preflight": "Checking workflow",
    "convert": "Converting source",
    "compile": "Preparing speech",
    "render_plan": "Planning speech",
    "render": "Rendering speech",
    "compose": "Composing audiobook",
    "export": "Writing M4B",
    "cleanup": "Cleaning intermediate audio",
}


def _stage_label(stage: str | None) -> str:
    if stage is None:
        return "Working"
    return _STAGE_LABELS.get(stage, stage.replace("_", " ").capitalize())


def _event_label(event: ApplicationEvent) -> str:
    label = _stage_label(event.stage)
    if event.selector:
        label = f"{label} · {event.selector}"
    elif event.package:
        label = f"{label} · {event.package}"
    if event.message:
        return f"{label}: {event.message}"
    if event.kind == "stage.started":
        return f"Starting {label.lower()}"
    if event.kind == "stage.completed":
        return f"Completed {label.lower()}"
    if event.current is not None and event.total is not None:
        return f"{label}: {event.current}/{event.total}"
    return f"{label}: {event.kind}"


@dataclass(frozen=True, slots=True)
class _ResolvedChapter:
    number: int | None
    title: str | None
    position: int | None
    total: int | None


class _ChapterProgressContext:
    def __init__(
        self,
        chapters: tuple[BookChapterView, ...],
        selected_chapters: str | None,
    ) -> None:
        self._by_number = {chapter.number: chapter for chapter in chapters}
        self._by_source_id = {
            chapter.source_id: chapter
            for chapter in chapters
            if chapter.source_id is not None
        }
        selector = selected_chapters if selected_chapters is not None else "all"
        try:
            selected_indices = parse_chapter_selection(selector, len(chapters))
        except ValueError:
            selected_indices = []
        selected_total = len(selected_indices)
        self._selected_positions = {
            chapters[index].number: (position, selected_total)
            for position, index in enumerate(selected_indices, 1)
        }

    def resolve(self, state: ProgressState) -> _ResolvedChapter | None:
        chapter = None
        if state.chapter_id is not None:
            chapter = self._by_source_id.get(state.chapter_id)
        if chapter is None and state.chapter_number is not None:
            chapter = self._by_number.get(state.chapter_number)

        number = chapter.number if chapter is not None else state.chapter_number
        title = chapter.title if chapter is not None else state.chapter_title
        if number is None and title is None:
            return None

        selection = self._selected_positions.get(number) if number is not None else None
        position, total = selection if selection is not None else (None, None)
        return _ResolvedChapter(number, title, position, total)


def _progress_bucket(current: int | None, total: int | None) -> int | None:
    if not _valid_counter_pair(current, total):
        return None
    return current * 10 // total


def _chapter_label(chapter: _ResolvedChapter) -> str:
    parts = []
    if chapter.position is not None and chapter.total is not None:
        parts.append(f"{chapter.position}/{chapter.total}")
    if chapter.number is not None:
        parts.append(str(chapter.number))
    if chapter.title:
        parts.append(chapter.title)
    return " · ".join(parts)


def _is_failure_event(event: ApplicationEvent) -> bool:
    return "failed" in event.kind or event.details.get("status") == "failed"


def _event_failure_message(event: ApplicationEvent) -> str | None:
    if not _is_failure_event(event):
        return None
    value = event.details.get("error_message")
    if isinstance(value, str) and value:
        return value
    return event.message if isinstance(event.message, str) and event.message else None


_LOW_VALUE_STATUS = frozenset(
    {
        "convert",
        "preflight",
        "render",
        "render plan",
        "compile",
        "compose",
        "export",
        "stage.progress",
        "stage.started",
        "stage.completed",
        "stage progress",
        "stage started",
        "stage completed",
        "started",
        "completed",
        "working",
    }
)


def _meaningful_status(event: ApplicationEvent) -> str | None:
    failure_message = _event_failure_message(event)
    if failure_message is not None:
        return failure_message
    if event.kind == "stage.reused":
        return "cached"
    message = event.message
    if not isinstance(message, str) or not message.strip():
        return None
    value = " ".join(message.casefold().replace("_", " ").split())
    if value in _LOW_VALUE_STATUS or value == _stage_label(event.stage).casefold():
        return None
    return message.strip()


def _valid_counter_pair(current: object, total: object) -> bool:
    return (
        type(current) is int
        and type(total) is int
        and total > 0
        and 0 <= current <= total
    )


def _live_description(
    state: ProgressState,
    chapter_context: _ChapterProgressContext,
    planned_stages: tuple[str, ...],
    status: str | None = None,
) -> str:
    label = _stage_label(state.stage)
    if state.stage is not None and state.stage in planned_stages:
        stage_number = planned_stages.index(state.stage) + 1
        label = f"{stage_number}/{len(planned_stages)} {label}"
    parts = [label]

    chapter = chapter_context.resolve(state)
    if chapter is not None:
        chapter_parts = []
        if chapter.position is not None and chapter.total is not None:
            chapter_parts.append(f"Ch {chapter.position}/{chapter.total}")
        if chapter.number is not None and chapter.title:
            chapter_parts.append(f"#{chapter.number} {chapter.title}")
        elif chapter.number is not None:
            chapter_parts.append(f"#{chapter.number}")
        elif chapter.title:
            chapter_parts.append(chapter.title)
        if chapter_parts:
            parts.append(" · ".join(chapter_parts))
    elif state.selector:
        parts.append(f"Selection {state.selector}")

    if status:
        parts.append(status)
    return " · ".join(parts)


def _chapter_key(
    state: ProgressState,
    context: _ChapterProgressContext,
) -> tuple[object, ...] | None:
    chapter = context.resolve(state)
    if chapter is not None:
        return (chapter.number, chapter.title, chapter.position, chapter.total)
    if any((state.chapter_id, state.chapter_number, state.chapter_title)):
        return (state.chapter_id, state.chapter_number, state.chapter_title)
    return None


def _line_label(
    event: ApplicationEvent,
    state: ProgressState,
    context: _ChapterProgressContext,
) -> str:
    if event.stage not in _STAGE_LABELS:
        return _event_label(event)

    parts = [_stage_label(event.stage)]
    if event.package and not event.selector:
        parts.append(event.package)
    if event.selector:
        parts.append(f"Selection {event.selector}")
    chapter = context.resolve(state)
    if chapter is not None:
        parts.append(f"Chapter {_chapter_label(chapter)}")

    details = []
    if _valid_counter_pair(event.current, event.total):
        percentage = event.current * 100 // event.total
        details.append(f"{event.current}/{event.total} ({percentage}%)")
    if state.reused:
        details.append("cached")
    status = _meaningful_status(event)
    if status and status != "cached":
        details.append(status)
    elif event.kind == "stage.started":
        details.append("starting")
    elif event.kind == "stage.completed":
        details.append("completed")
    if details:
        return f"{' · '.join(parts)}: {' · '.join(details)}"
    return " · ".join(parts)


def format_elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, whole_seconds = divmod(int(seconds), 60)
    hours, whole_minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{whole_minutes:02}:{whole_seconds:02}"
    return f"{whole_minutes:02}:{whole_seconds:02}"


class _CounterColumn(ProgressColumn):
    def __init__(
        self, current: Callable[[], int | None], total: Callable[[], int | None]
    ) -> None:
        super().__init__(table_column=Column(no_wrap=True))
        self._current = current
        self._total = total

    def render(self, task: Task) -> Text:
        del task
        current = self._current()
        total = self._total()
        if not _valid_counter_pair(current, total):
            return Text("")
        percentage = current * 100 // total
        return Text(f"{current}/{total} ({percentage}%)")


class _ElapsedColumn(ProgressColumn):
    def __init__(
        self,
        label: str,
        clock: Callable[[], float],
        started_at: Callable[[], float | None],
        finished_at: Callable[[], float | None],
    ) -> None:
        super().__init__(table_column=Column(no_wrap=True))
        self._label = label
        self._clock = clock
        self._started_at = started_at
        self._finished_at = finished_at

    def render(self, task: Task) -> Text:
        del task
        started_at = self._started_at()
        if started_at is None:
            return Text("")
        finished_at = self._finished_at()
        end = finished_at if finished_at is not None else self._clock()
        return Text(f"{self._label} {format_elapsed(max(0.0, end - started_at))}")


class _FailureSpinnerColumn(SpinnerColumn):
    def __init__(
        self,
        failed: Callable[[], bool],
        completed: Callable[[], bool],
    ) -> None:
        super().__init__()
        self._failed = failed
        self._completed = completed

    def __call__(self, task: Task) -> Text:
        return self.render(task)

    def render(self, task: Task) -> Text:
        if self._failed():
            return Text("✗", style="red")
        if self._completed():
            return Text("✓", style="green")
        return super().render(task)


class _StageEtaColumn(TimeRemainingColumn):
    def __init__(self, eligible: Callable[[], bool]) -> None:
        super().__init__(compact=True)
        self._eligible = eligible

    def render(self, task: Task) -> Text:
        if not self._eligible() or task.finished or task.time_remaining is None:
            return Text("")
        return Text.assemble("ETA ", super().render(task))


class ProgressRenderer(Protocol):
    def __call__(self, event: ApplicationEvent) -> None: ...

    @property
    def elapsed_seconds(self) -> float | None: ...

    def close(self, *, success: bool = False) -> None: ...


class NullReadioProgress:
    """Silent event sink for JSON output and machine capture."""

    def __call__(self, event: ApplicationEvent) -> None:
        del event

    @property
    def elapsed_seconds(self) -> float | None:
        return None

    def close(self, *, success: bool = False) -> None:
        return


class LineReadioProgress:
    """Milestone renderer for redirected output."""

    def __init__(
        self,
        console: Console | None = None,
        *,
        chapters: tuple[BookChapterView, ...] = (),
        selected_chapters: str | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.console = console or Console(stderr=True, highlight=False, markup=False)
        self.state = ProgressState()
        self._chapter_context = _ChapterProgressContext(chapters, selected_chapters)
        self._last_line: str | None = None
        self._last_bucket: int | None = None
        self._last_chapter_key: tuple[object, ...] | None = None
        self._clock = clock
        self._workflow_started_at: float | None = None
        self._workflow_finished_at: float | None = None

    @property
    def elapsed_seconds(self) -> float | None:
        if self._workflow_started_at is None:
            return None
        finished_at = self._workflow_finished_at
        end = finished_at if finished_at is not None else self._clock()
        return end - self._workflow_started_at

    def __call__(self, event: ApplicationEvent) -> None:
        if self.state.failed:
            return
        if self._workflow_started_at is None:
            self._workflow_started_at = self._clock()
        previous_stage = self.state.stage
        previous_chapter = self._last_chapter_key
        self.state.reduce(event)

        stage_changed = event.stage != previous_stage
        if stage_changed:
            self._last_bucket = None
        chapter = _chapter_key(self.state, self._chapter_context)
        chapter_changed = chapter != previous_chapter
        bucket = _progress_bucket(event.current, event.total)
        lifecycle = (
            event.kind
            in {
                "stage.started",
                "stage.completed",
                "stage.reused",
            }
            or self.state.failed
        )
        bucket_advanced = bucket is not None and (
            self._last_bucket is None or bucket > self._last_bucket
        )
        if lifecycle or stage_changed or chapter_changed or bucket_advanced:
            self._emit(
                _line_label(event, self.state, self._chapter_context),
                force=lifecycle or stage_changed or chapter_changed,
            )
            if bucket is not None:
                self._last_bucket = bucket
        self._last_chapter_key = chapter

    def _emit(self, line: str, *, force: bool = False) -> None:
        if line and (force or line != self._last_line):
            self.console.print(line)
            self._last_line = line

    def close(self, *, success: bool = False) -> None:
        if self._workflow_started_at is not None and self._workflow_finished_at is None:
            self._workflow_finished_at = self._clock()


class LiveReadioProgress:
    """Single-row Rich progress display for a Readio workflow."""

    def __init__(
        self,
        console: Console | None = None,
        *,
        chapters: tuple[BookChapterView, ...] = (),
        selected_chapters: str | None = None,
        workflow: WorkflowPlanView | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.console = console or Console(stderr=True, highlight=False, markup=False)
        self.state = ProgressState()
        self._chapter_context = _ChapterProgressContext(chapters, selected_chapters)
        self._planned_stages = (
            tuple(step.stage for step in workflow.steps) if workflow else ()
        )
        self._clock = clock
        self._workflow_started_at: float | None = None
        self._workflow_finished_at: float | None = None
        self._stage_started_at: float | None = None
        self._stage_finished_at: float | None = None
        self._task: int | None = None
        self._progress_started = False
        self._eta_first_sample_at: float | None = None
        self._eta_last_current: int | None = None
        self._eta_total: int | None = None
        self._eta_sample_count = 0
        self._progress = Progress(
            _FailureSpinnerColumn(
                lambda: self.state.failed,
                lambda: self.state.completed,
            ),
            TextColumn(
                "{task.description}",
                style="progress.description",
                markup=False,
                table_column=Column(ratio=3, no_wrap=True, overflow="ellipsis"),
            ),
            BarColumn(
                bar_width=None,
                table_column=Column(ratio=1, no_wrap=True),
            ),
            _CounterColumn(lambda: self.state.current, lambda: self.state.total),
            _ElapsedColumn(
                "stage",
                self._clock,
                lambda: self._stage_started_at,
                lambda: self._stage_finished_at,
            ),
            _ElapsedColumn(
                "total",
                self._clock,
                lambda: self._workflow_started_at,
                lambda: self._workflow_finished_at,
            ),
            _StageEtaColumn(self._has_stage_eta),
            console=self.console,
            refresh_per_second=4,
            expand=True,
        )

    @property
    def elapsed_seconds(self) -> float | None:
        if self._workflow_started_at is None:
            return None
        finished_at = self._workflow_finished_at
        end = finished_at if finished_at is not None else self._clock()
        return end - self._workflow_started_at

    def __call__(self, event: ApplicationEvent) -> None:
        if self.state.failed:
            return
        now = self._clock()
        if self._workflow_started_at is None:
            self._workflow_started_at = now

        stage_started = (
            self._task is None
            or event.stage != self.state.stage
            or event.kind == "stage.started"
        )
        self.state.reduce(event)
        if stage_started:
            self._stage_started_at = now
            self._stage_finished_at = None
            self._reset_eta()
        self._observe_eta(event, now)

        status = self.state.message if self.state.failed else _meaningful_status(event)
        description = _live_description(
            self.state,
            self._chapter_context,
            self._planned_stages,
            status,
        )
        if self.state.failed:
            description = f"✗ {description}"
        elif self.state.completed:
            description = f"✓ {description}"
        if stage_started:
            if self._task is not None:
                self._progress.remove_task(self._task)
            self._task = self._progress.add_task(
                description,
                total=self.state.total,
                completed=self.state.current if self.state.current is not None else 0,
            )
        else:
            assert self._task is not None
            self._progress.update(self._task, description=description)
            if event.current is not None or event.total is not None:
                if _valid_counter_pair(self.state.current, self.state.total):
                    self._progress.update(
                        self._task,
                        total=self.state.total,
                        completed=self.state.current,
                    )
                else:
                    self._progress.remove_task(self._task)
                    self._task = self._progress.add_task(
                        description,
                        total=None,
                        completed=0,
                    )

        if self.state.completed:
            self._complete_task()
            self._stage_finished_at = self._stage_finished_at or now
            self._reset_eta()
        elif self.state.failed:
            self._stage_finished_at = self._stage_finished_at or now
            self._reset_eta()

        if not self._progress_started:
            self._progress.start()
            self._progress_started = True
        self._progress.refresh()

    def _complete_task(self) -> None:
        if self._task is None:
            return
        if self.state.total is None:
            self._progress.update(self._task, total=1, completed=1)
        else:
            self._progress.update(
                self._task,
                total=self.state.total,
                completed=self.state.total,
            )

    def _reset_eta(self) -> None:
        self._eta_first_sample_at = None
        self._eta_last_current = None
        self._eta_total = None
        self._eta_sample_count = 0

    def _observe_eta(self, event: ApplicationEvent, now: float) -> None:
        if self.state.failed or self.state.completed or self.state.reused:
            self._reset_eta()
            return
        if event.current is None and event.total is None:
            return
        current, total = self.state.current, self.state.total
        if not _valid_counter_pair(current, total):
            self._reset_eta()
            return
        if (
            self._eta_first_sample_at is None
            or self._eta_total != total
            or (self._eta_last_current is not None and current < self._eta_last_current)
        ):
            self._reset_eta()
            self._eta_first_sample_at = now
            self._eta_last_current = current
            self._eta_total = total
            self._eta_sample_count = 1
        elif self._eta_last_current is not None and current > self._eta_last_current:
            self._eta_last_current = current
            self._eta_sample_count += 1

    def _has_stage_eta(self) -> bool:
        current = self.state.current
        total = self.state.total
        return (
            self._workflow_finished_at is None
            and self._stage_finished_at is None
            and not self.state.completed
            and not self.state.reused
            and not self.state.failed
            and _valid_counter_pair(current, total)
            and current > 0
            and current < total
            and self._eta_sample_count >= 2
            and self._eta_first_sample_at is not None
            and self._clock() - self._eta_first_sample_at >= 2.0
        )

    def close(self, *, success: bool = False) -> None:
        if self._workflow_started_at is None or self._workflow_finished_at is not None:
            return
        now = self._clock()
        self._workflow_finished_at = now
        if success:
            self._complete_task()
            self.state.completed = True
        if self._stage_finished_at is None:
            self._stage_finished_at = now
        self._reset_eta()
        if self._progress_started:
            self._progress.refresh()
            self._progress.stop()
            self._progress_started = False


class RichReadioProgress(LineReadioProgress):
    """Compatibility name for the milestone progress renderer."""

    def __init__(
        self,
        console: Console | None = None,
        *,
        json_mode: bool = False,
        chapters: tuple[BookChapterView, ...] = (),
        selected_chapters: str | None = None,
    ) -> None:
        super().__init__(
            console=console,
            chapters=chapters,
            selected_chapters=selected_chapters,
        )
        self._silent = json_mode

    def __call__(self, event: ApplicationEvent) -> None:
        if not self._silent:
            super().__call__(event)

    def close(self, *, success: bool = False) -> None:
        if not self._silent:
            super().close(success=success)
