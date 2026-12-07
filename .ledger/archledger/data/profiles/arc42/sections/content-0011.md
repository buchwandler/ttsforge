---
schema_version: 4
id: content-0011
kind: content
type: section
section: risks_and_technical_debt
title: Risks and Technical Debt
order: 110
status: accepted
version: 2
body_format: markdown
---

The application depends on the bounded Readio API version and its workflow and model
semantics. The local API can access local files, so exposure beyond the intended
loopback boundary would increase risk. Model operation history is process-local and is
lost on restart; interrupted conversion jobs require a retry. These are operational
constraints rather than an exhaustive risk assessment.

Sources: `pyproject.toml`, `docs/server.md`, `docs/application-architecture.md`.
