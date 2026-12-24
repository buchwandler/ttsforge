# ADR 0001: Runtime authority and worker protocol audit

- Status: Accepted for implementation planning
- Date: 2026-12-23
- Audited revision: `fe64c7909bfde86925fc91054d79053cbb7147d1`
- Scope: current TTSForge and installed Readio public surface

## Context

The runtime and worker brief requires TTSForge to own runtime configuration and
normalized worker transport while leaving specialist dependency semantics, workflow
state and artifact ownership with Readio and its specialists. This audit records current
HEAD and local capability evidence before behavior changes. It does not treat the
historical contract snapshot as evidence about this checkout.

## Observed baseline

- Project metadata declares Python `>=3.10`, TTSForge dependencies include
  `readio>=0.6.11,<0.7`, and the repository has no uv lockfile or runtime-spec schema.
  The active interpreter is Python 3.13.17. Installed distributions report TTSForge
  `0.5.1.dev3+g4e185dcc8.d19800101` and Readio `0.6.14`; uv `0.11.21` is available.
- Available host is Linux x86_64. `ffmpeg` and `ffprobe` resolve on PATH. Docker and
  `nvidia-smi` do not. This does not certify any engine or accelerator configuration.
- The CLI in `ttsforge/cli/app.py` exposes conversion, status, discovery, and local
  `serve` commands. It has no `runtime` command group. The optional local API and
  standalone CLI are separate frontends over shared application services.
- The Studio OpenAPI file declares 53 paths and 58 operations. Its local-only surface
  includes preflight, persistent jobs, event history and cancellation.
  `docs/studio-api.md` documents the current capability map and normalized runtime
  status.
- `ttsforge/application/conversion.py` centralizes preparation and execution.
  `AudiobookApplicationService.preflight` delegates to the Readio-backed workflow
  inspection; render delegates to the same backend. Setup preparation applies source
  defaults, chapter selection, saved configuration and variants. Preparation can save
  configuration and ensure spaCy, so it is not inherently read-only.
- `ttsforge/readio_backend.py` is the production adapter importing `readio.api`. Readio
  0.6.14 publicly exposes source inspection, engine/model/voice discovery, workflow
  inspection, status, render, workflow events, cancellation tokens, structured workflow
  results and runtime-provider APIs. The installed public API has no `inventory`,
  `inspect_state`, `resolve_setup`, `preflight`, `cancel`, or `ping` method on `Readio`.
  Public workflow inspection, status and render are available; artifact refs and
  workflow-state types exist, but no generic authoritative portability inventory API was
  identified.
- The existing `ttsforge/server/worker.py` is an isolated one-request JSON worker, not a
  negotiated JSONL session. `ttsforge/server/jobs.py` supervises subprocesses, bounds
  protocol lines at 1 MiB, stores event history and terminates process trees. Worker
  stdout is separated from diagnostics. `ApplicationEvent` already normalizes stage,
  kind, message, package, selector, current/total, elapsed time and details. The current
  coordinator does not expose a worker-neutral frozen preflight token or generic
  artifact manifest.
- Readio's `Readio.render` accepts progress and cancellation and can return a report
  with stage records. TTSForge maps report fields to a result, but the audit has not
  established that every successful return proves the final workflow state is reusable
  and every output passes an independent integrity check. Do not equate process success
  or audio-file presence with completion.
- This repository has an active Releaseledger manifest and data store. Releaseledger
  reports healthy, version 0.5.0. Release 0.5.4 is planned from 0.5.3 with one entry and
  a drifted stored Git snapshot. `docs/changelog.md` contains generated release history
  through 0.5.3 and an unreleased 0.5.4 section. Git tags include 0.5.4, while the
  checkout describes as `v0.5.4-1-gfe64c79`. No release action or version assumption is
  implied by this audit.
- No Docker executable is available, so local container builds and smoke tests cannot be
  claimed. No evidence currently supports a CUDA image digest or real GPU certification.

## Ownership and decisions

1. Keep `ttsforge/readio_backend.py` as the sole production Readio adapter and keep CLI,
   API and worker operations on the shared application services. Do not reconstruct
   workflow state from filesystem counts.
2. Implement only public, testable contracts. Gate completion verification, artifact
   portability or runtime combinations when upstream public APIs cannot establish the
   relevant invariant. Record an explicit upstream contract gap instead of importing
   private specialist internals.
3. Add runtime-spec and protocol schemas as versioned package/repository artifacts. Keep
   secrets, absolute caches and arbitrary package sources out of portable requests. Do
   not install dependencies from worker requests.
4. Treat the current worker as reusable execution logic, not as the protocol itself. Add
   a separate control/transport layer without changing the existing one-shot worker or
   Studio OpenAPI contract unless a regression test proves compatibility.
5. Keep preflight side effects explicit and policy-controlled. Revalidate request and
   runtime identity before execution; do not silently repeat mutating setup during
   remote execution.
6. Mark portability unknown where owner validation is absent. Do not rewrite
   Readio-owned paths or certify cross-machine reuse from hashes alone.
7. Define CPU/CUDA image builds and CI gates, but do not publish or advertise hardware
   support without actual build, provenance and hardware test evidence.

## Gaps and release gates

- No runtime-spec, target lock, runtime plan/sync/doctor CLI, staged environment
  provisioner, image definitions or protocol-v1 schemas exist at the audited revision.
- Readio exposes workflow inspection/status/render and report types, but this audit did
  not find a generic owner-backed artifact inventory and portability contract. Exact
  completion/reuse guarantees need focused public API contract tests; if absent,
  affected success or relocation claims must remain gated.
- The installed Readio capabilities report runnable engines locally, but this is an
  observation of one host, not a supported-platform matrix. Engine metadata and
  dependency profiles must come from public specialist metadata rather than TTSForge
  guesses.
- Docker, GPU hardware and CUDA driver evidence are unavailable in this environment.
  Native/Docker integration and hardware claims remain unverified.
- The existing release 0.5.4 record has snapshot drift. Release state must not be
  changed as part of this audit. Any later release entry/build belongs to the project
  release workflow and needs an explicit version decision.

## Evidence and follow-up

Source inspected: `pyproject.toml`, `ttsforge/cli/app.py`,
`ttsforge/application/conversion.py`, `ttsforge/application/service.py`,
`ttsforge/application/events.py`, `ttsforge/readio_backend.py`,
`ttsforge/server/worker.py`, `ttsforge/server/jobs.py`, `ttsforge/server/app.py`,
`docs/studio-api.md`, `docs/api/openapi-v1.json`, `docs/changelog.md`, and
`.ledger/ledger.toml`.

Runtime evidence: Python 3.13.17, TTSForge 0.5.1.dev3+g4e185dcc8.d19800101, Readio
0.6.14, uv 0.11.21, Linux x86_64, ffmpeg and ffprobe present, Docker and nvidia-smi
absent. Releaseledger status was healthy; 0.5.4 was planned with a drifted snapshot.
These are local observations, not universal support claims.

Next, capture golden CLI/API/preflight/variant/partial-state/event regression tests
before making implementation changes. Then implement the accepted plan in independently
testable runtime and worker increments. Keep external, Docker, GPU and cross-machine
evidence distinct from mocked tests.

## Golden regression baseline

Before implementation changes, the focused existing regression suite passed:

```text
python -m pytest -q tests/test_cli_app.py tests/test_readio_cli.py tests/test_application_conversion.py tests/test_application_service.py tests/test_application_events.py tests/test_readio_progress.py tests/test_server_contract.py tests/test_server_worker.py tests/test_server_jobs.py tests/test_server_job_api.py tests/test_server_api.py
203 passed in 22.30s
```

This baseline exercises CLI conversion and variants, normalized progress, worker
stdout/error/cancellation behavior, process supervision, API job lifecycle, and the
checked-in Studio OpenAPI contract. Non-rendering workflow preflight is the current
dry-run equivalent and has a test asserting that it does not execute rendering. The CLI
has no separate `--dry-run` option at this revision; this is an observed contract gap,
not an added behavior assumption.

## Artifact inventory follow-up

A public-API check against the installed Readio 0.6.14 confirmed that `WorkflowStep`
exposes `inputs` and `outputs` as `WorkflowArtifactRef` values with `kind`, `owner`,
optional `path`, `identity`, and `state`. TTSForge now maps these references for worker
state inspection and hashes only their explicit file paths. It does not scan project
directories.

Readio's public references do not certify relocation or define a complete portable
project inventory. The worker manifest is scoped to those workflow references, verifies
stable file reads and SHA-256 values, binds them to request and runtime identities,
reports portability as `unknown`, and refuses import. This narrows the earlier gap from
absent artifact references to missing completeness and portability guarantees.
