---
schema_version: 4
id: content-0004
kind: content
type: section
section: solution_strategy
title: Solution Strategy
order: 40
status: accepted
version: 2
body_format: markdown
---

Separate frontend-specific presentation and transport from synchronous application
services. Normalize Readio requests, events, results and errors at one adapter boundary.
Keep rendering and workflow state owned by Readio. Run long conversions in child
processes supervised by the local API.

Sources: `ttsforge/application/`, `ttsforge/readio_backend.py`,
`ttsforge/server/jobs.py`.
