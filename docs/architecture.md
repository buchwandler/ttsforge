---
title: "Architecture Documentation"
version: 1
generator: "archledger 0.4.0"
arc42_template_version: "9.0-EN"
---

# Architecture Documentation

Generated from archledger records. Do not edit this generated file directly.

# Introduction and Goals

TTSForge provides an audiobook workflow for EPUB and document users through a CLI and a
local HTTP API for Studio. It resolves project setup and delegates planning and audio
rendering to Readio. The supported product interfaces are the CLI and the versioned
Studio API, not the internal Python services.

Sources: `README.md`, `docs/application-architecture.md`, `docs/studio-api.md`.

## Requirements Overview

<!-- archledger: no accepted records for this section yet -->

## Quality Goals

<!-- archledger: no accepted records for this section yet -->

## Stakeholders

<!-- archledger: no accepted records for this section yet -->

# Architecture Constraints

The package requires Python 3.10 or later and Readio `>=0.6.11,<0.7`. The base
installation is provider-neutral; server dependencies are optional. The local server is
limited to loopback and uses bearer authentication. Readio's public API is the
production integration boundary.

Sources: `pyproject.toml`, `ttsforge/readio_backend.py`, `docs/server.md`.

<!-- archledger: no accepted records for this section yet -->

# Context and Scope

Users interact with the CLI; Studio interacts with the local `/api/v1` HTTP interface.
TTSForge accesses local source files, project directories, outputs and server state.
Readio handles workflow execution, persistent intent and profile formats, engine
integrations, stage reuse and export. TTSForge does not ship a Studio frontend.

Sources: `docs/application-architecture.md`, `docs/server.md`.

## Business Context

<!-- archledger: no accepted records for this section yet -->

## Technical Context

<!-- archledger: no accepted records for this section yet -->

# Solution Strategy

Separate frontend-specific presentation and transport from synchronous application
services. Normalize Readio requests, events, results and errors at one adapter boundary.
Keep rendering and workflow state owned by Readio. Run long conversions in child
processes supervised by the local API.

Sources: `ttsforge/application/`, `ttsforge/readio_backend.py`,
`ttsforge/server/jobs.py`.

## Strategy Items

<!-- archledger: no accepted records for this section yet -->

# Building Block View

- `ttsforge/cli/`: command handling, interactive setup and terminal presentation.
- `ttsforge/application/`: shared setup, conversion, catalog, preview, library,
  narration, quality control and resource services, plus models and errors.
- `ttsforge/readio_backend.py`: adapter to `readio.api`.
- `ttsforge/server/`: FastAPI transport, authentication, request models, job storage and
  supervision, resource operations and routers.
- `ttsforge/audiobook.py` and setup helpers: audiobook workflow coordination.

The CLI and server use application services; the server does not depend on the CLI. See
`tests/test_import_boundaries.py` and `docs/application-architecture.md`.

<!-- archledger: no accepted records for this section yet -->

# Runtime View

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

<!-- archledger: no accepted records for this section yet -->

# Deployment View

Install the Python package for the CLI. The optional `server` extra installs the HTTP
stack; `desktop` and `studio` also include Readio document and spaCy extras. The local
API binds to loopback, normally port 8765, and publishes a readiness record. Its state
directory holds imported sources and a SQLite job store. Studio is an external client.

Sources: `pyproject.toml`, `docs/server.md`.

<!-- archledger: no accepted records for this section yet -->

# Cross-cutting Concepts

The HTTP API uses strict transport models and a versioned OpenAPI contract. Except for
health, `/api/v1` endpoints require a bearer token. Origins are restricted and wildcard
origins are rejected. Job state and bounded event history are persisted in SQLite;
queued jobs resume after restart, while interrupted running jobs are marked failed.
Readio errors and progress events are mapped to application-facing representations.

Sources: `docs/server.md`, `ttsforge/server/auth.py`, `ttsforge/server/job_store.py`,
`ttsforge/readio_backend.py`.

<!-- archledger: no accepted records for this section yet -->

# Architecture Decisions

Observed architectural choices include using Readio's public API as the sole integration
seam, sharing application services between CLI and server, keeping HTTP dependencies
optional, and isolating server conversion jobs in child processes. These are
descriptions of the current implementation, not historical decision records.

Sources: `docs/application-architecture.md`, `pyproject.toml`,
`ttsforge/server/jobs.py`.

<!-- archledger: no accepted records for this section yet -->

# Quality Requirements

The repository checks the API contract, dependency and import boundaries, packaging,
conversion workflows, server authentication and job handling with pytest. Documentation
builds and CI configuration provide additional checks. These tests are evidence of
intended behavior, not quantitative performance targets.

Sources: `tests/test_import_boundaries.py`, `tests/test_server_contract.py`,
`tests/test_server_jobs.py`, `tests/test_packaging.py`, `.github/workflows/`.

## Quality Requirements Overview

<!-- archledger: no accepted records for this section yet -->

## Quality Scenarios

<!-- archledger: no accepted records for this section yet -->

# Risks and Technical Debt

The application depends on the bounded Readio API version and its workflow and model
semantics. The local API can access local files, so exposure beyond the intended
loopback boundary would increase risk. Model operation history is process-local and is
lost on restart; interrupted conversion jobs require a retry. These are operational
constraints rather than an exhaustive risk assessment.

Sources: `pyproject.toml`, `docs/server.md`, `docs/application-architecture.md`.

## Risk Overview

<!-- archledger: no accepted records for this section yet -->

# Glossary

- **Readio**: dependency responsible for workflow planning and rendering.
- **Project**: directory containing persistent audiobook setup and related state.
- **Preflight**: setup and workflow preparation before rendering.
- **Studio**: external client of the local HTTP API.
- **SSMD**: speech-oriented Markdown used in a persistent project bundle.

Sources: `docs/index.md`, `docs/application-architecture.md`.

<!-- archledger: no accepted records for this section yet -->
