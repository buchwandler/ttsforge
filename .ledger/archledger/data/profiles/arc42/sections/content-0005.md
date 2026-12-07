---
schema_version: 4
id: content-0005
kind: content
type: section
section: building_block_view
title: Building Block View
order: 50
status: accepted
version: 2
body_format: markdown
---

- `ttsforge/cli/`: command handling, interactive setup and terminal presentation.
- `ttsforge/application/`: shared setup, conversion, catalog, preview, library,
  narration, quality control and resource services, plus models and errors.
- `ttsforge/readio_backend.py`: adapter to `readio.api`.
- `ttsforge/server/`: FastAPI transport, authentication, request models, job storage and
  supervision, resource operations and routers.
- `ttsforge/audiobook.py` and setup helpers: audiobook workflow coordination.

The CLI and server use application services; the server does not depend on the CLI. See
`tests/test_import_boundaries.py` and `docs/application-architecture.md`.
