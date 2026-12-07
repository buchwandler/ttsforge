---
schema_version: 4
id: content-0008
kind: content
type: section
section: cross_cutting_concepts
title: Cross-cutting Concepts
order: 80
status: accepted
version: 2
body_format: markdown
---

The HTTP API uses strict transport models and a versioned OpenAPI contract. Except for
health, `/api/v1` endpoints require a bearer token. Origins are restricted and wildcard
origins are rejected. Job state and bounded event history are persisted in SQLite;
queued jobs resume after restart, while interrupted running jobs are marked failed.
Readio errors and progress events are mapped to application-facing representations.

Sources: `docs/server.md`, `ttsforge/server/auth.py`, `ttsforge/server/job_store.py`,
`ttsforge/readio_backend.py`.
