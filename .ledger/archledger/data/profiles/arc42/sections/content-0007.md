---
schema_version: 4
id: content-0007
kind: content
type: section
section: deployment_view
title: Deployment View
order: 70
status: accepted
version: 2
body_format: markdown
---

Install the Python package for the CLI. The optional `server` extra installs the HTTP
stack; `desktop` and `studio` also include Readio document and spaCy extras. The local
API binds to loopback, normally port 8765, and publishes a readiness record. Its state
directory holds imported sources and a SQLite job store. Studio is an external client.

Sources: `pyproject.toml`, `docs/server.md`.
