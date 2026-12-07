---
schema_version: 4
id: content-0009
kind: content
type: section
section: architecture_decisions
title: Architecture Decisions
order: 90
status: accepted
version: 2
body_format: markdown
---

Observed architectural choices include using Readio's public API as the sole integration
seam, sharing application services between CLI and server, keeping HTTP dependencies
optional, and isolating server conversion jobs in child processes. These are
descriptions of the current implementation, not historical decision records.

Sources: `docs/application-architecture.md`, `pyproject.toml`,
`ttsforge/server/jobs.py`.
