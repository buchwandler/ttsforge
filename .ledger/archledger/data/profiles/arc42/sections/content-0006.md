---
schema_version: 4
id: content-0006
kind: content
type: section
section: runtime_view
title: Runtime View
order: 60
status: accepted
version: 2
body_format: markdown
---

For a conversion, TTSForge inspects the source, resolves project paths and settings,
validates setup, persists requested setup and asks Readio for a workflow plan. After
confirmation, Readio executes the render and supplies progress events. Server preflight
may provision spaCy, claim an imported source and create an output parent, but does not
render. A submitted server job runs in an isolated worker process.

Model inventory and lifecycle operations pass through the resource service and Readio.
The server serializes model operations and restricts mutations while audiobook jobs are
active.

Sources: `docs/application-architecture.md`, `ttsforge/server/jobs.py`,
`ttsforge/server/resource_operations.py`.
