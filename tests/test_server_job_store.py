from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from ttsforge.server.job_store import SqliteJobStore, StoredJob, StoredJobEvent
from ttsforge.server.models import JobStatusResponseModel


def _job(job_id: str) -> StoredJob:
    return StoredJob(
        id=job_id,
        state="queued",
        request_json="{}",
        explicit_fields_json="[]",
        project=None,
        narration_id=None,
        output=None,
        created_at="2026-11-22T12:00:00+00:00",
        started_at=None,
        finished_at=None,
        progress_json=None,
        result_json=None,
        error_json=None,
        cancellation_requested=False,
        event_sequence=0,
    )


def _event(sequence: int, state: str) -> StoredJobEvent:
    return StoredJobEvent(
        sequence=sequence,
        timestamp=f"2026-11-22T12:00:0{sequence}+00:00",
        event={"type": "job.state", "state": state},
    )


def test_sqlite_job_store_persists_fifo_jobs_and_bounded_events(tmp_path: Path) -> None:
    database = tmp_path / "jobs.sqlite3"
    store = SqliteJobStore(database)
    first = store.create_job(_job("first"), _event(1, "queued"))
    second = store.create_job(_job("second"), _event(1, "queued"))

    running = replace(first, state="running", event_sequence=2)
    store.append_event(running, _event(2, "running"), limit=2)
    completed = replace(running, state="completed", event_sequence=3)
    store.append_event(completed, _event(3, "completed"), limit=2)
    store.update_job(replace(second, cancellation_requested=True))
    store.close()

    reopened = SqliteJobStore(database)
    jobs = reopened.list_jobs()
    assert [job.id for job in jobs] == ["first", "second"]
    assert [(job.id, job.queue_order) for job in jobs] == [("first", 1), ("second", 2)]
    assert jobs[0].state == "completed"
    assert jobs[1].cancellation_requested is True
    assert [event.sequence for event in reopened.list_events("first")] == [2, 3]
    assert [job.id for job in reopened.pending_jobs()] == ["second"]

    reopened.delete_jobs(("first",))
    assert reopened.get_job("first") is None
    assert reopened.list_events("first") == ()
    third = reopened.create_job(_job("third"), _event(1, "queued"))
    assert third.queue_order == 3
    reopened.close()


def test_current_schema_migrates_to_tagged_mixed_jobs_without_losing_history(
    tmp_path: Path,
) -> None:
    database = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            request_json TEXT NOT NULL,
            explicit_fields_json TEXT NOT NULL,
            project TEXT,
            narration_id TEXT,
            output TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            progress_json TEXT,
            result_json TEXT,
            error_json TEXT,
            cancellation_requested INTEGER NOT NULL DEFAULT 0,
            event_sequence INTEGER NOT NULL DEFAULT 0,
            queue_order INTEGER NOT NULL UNIQUE,
            retry_of TEXT
        );
        CREATE TABLE job_queue_sequence (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            next_order INTEGER NOT NULL
        );
        CREATE INDEX jobs_queue_order_idx ON jobs(state, queue_order);
        CREATE TABLE job_events (
            job_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            timestamp TEXT NOT NULL,
            event_json TEXT NOT NULL,
            PRIMARY KEY (job_id, sequence),
            FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
        );
        INSERT INTO jobs VALUES (
            'old-a', 'completed', '{"source":"book-a.epub"}', '["voice"]',
            '/books/a.ttsforge', 'narration-a', '/books/a.m4b',
            '2026-11-22T12:00:00+00:00', '2026-11-22T12:01:00+00:00',
            '2026-11-22T12:02:00+00:00', '{"stage":"export"}',
            '{"output":"/books/a.m4b"}', NULL, 0, 2, 4, NULL
        );
        INSERT INTO jobs VALUES (
            'old-b', 'queued', '{"source":"book-b.epub"}', '[]',
            '/books/b.ttsforge', 'narration-b', '/books/b.m4b',
            '2026-11-22T12:03:00+00:00', NULL, NULL, NULL, NULL, NULL, 0, 1, 7,
            'old-a'
        );
        INSERT INTO job_events VALUES
            ('old-a', 1, '2026-11-22T12:00:00+00:00', '{"state":"queued"}'),
            ('old-a', 2, '2026-11-22T12:01:00+00:00', '{"state":"completed"}'),
            ('old-b', 1, '2026-11-22T12:03:00+00:00', '{"state":"queued"}');
        """
    )
    connection.commit()
    connection.close()

    store = SqliteJobStore(database)
    migrated = store.list_jobs()
    assert [(job.id, job.queue_order, job.kind) for job in migrated] == [
        ("old-a", 4, "audiobook"),
        ("old-b", 7, "audiobook"),
    ]
    assert migrated[0].narration_id == "narration-a"
    assert migrated[0].workspace is None
    assert migrated[0].request_json == '{"source":"book-a.epub"}'
    assert migrated[0].explicit_fields_json == '["voice"]'
    assert migrated[0].result_json == '{"output":"/books/a.m4b"}'
    assert migrated[0].progress_json == '{"stage":"export"}'
    assert migrated[0].state == "completed"
    assert migrated[1].retry_of == "old-a"
    assert [event.sequence for event in store.list_events("old-a")] == [1, 2]
    document_retry = replace(
        _job("document-retry"),
        kind="document",
        retry_of="old-b",
        request_json='{"source":"document.ssmd"}',
        workspace="/workspace/document",
    )
    created = store.create_job(document_retry, _event(1, "queued"))
    assert created.queue_order == 8
    store.append_event(
        replace(created, state="running", event_sequence=2),
        _event(2, "running"),
        limit=10,
    )
    store.close()

    reopened = SqliteJobStore(database)
    mixed = reopened.list_jobs()
    assert [(job.id, job.kind, job.queue_order) for job in mixed] == [
        ("old-a", "audiobook", 4),
        ("old-b", "audiobook", 7),
        ("document-retry", "document", 8),
    ]
    assert mixed[1].narration_id == "narration-b"
    assert mixed[2].retry_of == "old-b"
    assert mixed[2].state == "running"
    assert mixed[2].workspace == "/workspace/document"
    assert [event.sequence for event in reopened.list_events("old-a")] == [1, 2]
    document_events = reopened.list_events("document-retry")
    assert [event.sequence for event in document_events] == [1, 2]
    assert [job.id for job in reopened.pending_jobs()] == ["old-b"]
    reopened.close()


def test_job_status_serializes_kind_tagged_document_result() -> None:
    status = JobStatusResponseModel.model_validate(
        {
            "id": "document-job",
            "kind": "document",
            "state": "completed",
            "created_at": "2026-11-22T12:00:00+00:00",
            "started_at": "2026-11-22T12:01:00+00:00",
            "finished_at": "2026-11-22T12:02:00+00:00",
            "project": None,
            "output": "/documents/render.mp3",
            "narration_id": None,
            "retry_of": "original-document-job",
            "event_sequence": 3,
            "progress": None,
            "result": {
                "output": "/documents/render.mp3",
                "workspace": None,
                "workspace_mode": "temporary",
                "executed_stages": ["render", "export"],
                "reused_stages": ["convert"],
                "warnings": [],
                "variant": "cast-a",
                "report": None,
            },
            "error": None,
        }
    )

    serialized = status.model_dump(mode="json")
    assert serialized["kind"] == "document"
    assert serialized["result"]["variant"] == "cast-a"
    assert serialized["retry_of"] == "original-document-job"
