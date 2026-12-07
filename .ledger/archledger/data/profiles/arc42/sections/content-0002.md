---
schema_version: 4
id: content-0002
kind: content
type: section
section: architecture_constraints
title: Architecture Constraints
order: 20
status: accepted
version: 2
body_format: markdown
---

The package requires Python 3.10 or later and Readio `>=0.6.11,<0.7`. The base
installation is provider-neutral; server dependencies are optional. The local server is
limited to loopback and uses bearer authentication. Readio's public API is the
production integration boundary.

Sources: `pyproject.toml`, `ttsforge/readio_backend.py`, `docs/server.md`.
