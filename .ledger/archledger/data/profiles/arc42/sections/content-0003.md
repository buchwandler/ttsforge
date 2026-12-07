---
schema_version: 4
id: content-0003
kind: content
type: section
section: context_and_scope
title: Context and Scope
order: 30
status: accepted
version: 2
body_format: markdown
---

Users interact with the CLI; Studio interacts with the local `/api/v1` HTTP interface.
TTSForge accesses local source files, project directories, outputs and server state.
Readio handles workflow execution, persistent intent and profile formats, engine
integrations, stage reuse and export. TTSForge does not ship a Studio frontend.

Sources: `docs/application-architecture.md`, `docs/server.md`.
