# Audiobook variant management source audit

This audit records the TTSForge checkout and locally available public contracts before
task-0067 behavior changes. The implementation brief
`ttsforge_audiobook_variant_management.md` remains authoritative. No behavior changes
were made for this audit.

## Checkout and dependency evidence

- TTSForge HEAD: `c6a9bcf` (`v0.5.4-6-gc6a9bcf`); no release number is being selected
  here. `pyproject.toml` uses `setuptools_scm` dynamic versioning.
- Sibling checkouts inspected: Readio `v0.6.16-2-g386c4cb`, VoiceRender `v0.2.19`,
  AudioExport `v0.1.10`, AudioCompose `v0.3.15-1-g4c009cb`. Their worktrees were clean
  at audit time.
- Editable packages imported from those local checkouts. Distribution metadata reported
  Readio `0.6.17.dev1+g86c8e3749`, VoiceRender `0.2.19`, AudioExport `0.1.10`,
  AudioCompose `0.3.16.dev1+g4c009cbfc`. This metadata/source revision difference is
  environment evidence, not proof of what an index install resolves.
- TTSForge originally declared `readio>=0.6.15,<0.7`. The local Readio history places
  `feat: add retention policy` at `v0.6.15-1`, and the `v0.6.16` tag contains that
  commit. TTSForge now requires `readio>=0.6.16,<0.7`, the first tagged release with the
  retention APIs used for scoped inspection and cleanup. Dependency and public-API
  contract tests cover this floor. VoiceRender remains `>=0.2.17,<0.3`.

## Existing TTSForge workflow

- `ttsforge/cli/app.py`: `convert` is the ordinary convert entry point. The `narration`
  Typer app already provides `list`, `info`, `create`, `preflight`, `render`, and
  `delete`. `convert --new-variant` is a deprecated compatibility path. Ordinary
  `convert` does not currently list variants or offer an existing-project action menu.
  Interaction policy is in `ttsforge/cli/interaction.py`.
- `ttsforge/application/narrations.py`:
  `NarrationApplicationService.list/get/create/prepare_setup/create_from_preparation/validate_selection/request_for_render/profile_path/delete`
  implement additional narration setup and selection. Listing includes the primary and
  specialist-discovered variant directories, but `NarrationView` has no derived workflow
  completion state. New setup inherits shared values from the primary root setup.
  `_configuration_variant_key` uses canonical JSON but truncates SHA-256 to eight hex
  characters; current fields are engine, target, voice, engine options, pronunciation
  and speed. `_resolve_variant_output` creates display-name-based paths and checks
  existing paths and saved outputs, not the associated sidecar, case-folded names or
  cross-process reservation. `_write_display_name` writes metadata directly rather than
  atomically.
- `ttsforge/application/service.py`:
  `AudiobookApplicationService.prepare_setup/save_setup/preflight/render/list_variants`
  owns TTSForge setup orchestration and delegates workflow decisions to the backend.
  `ttsforge/application/conversion.py:ConversionCoordinator.prepare` persists setup or a
  new variant before workflow preflight completes; the CLI's final audiobook
  confirmation follows this preparation. This timing must be checked against the brief's
  no-committed-variant-on-cancel rule.
- `ttsforge/application/models.py`: `NarrationView`, `ProjectVariantView`,
  `AudiobookRequest`, `ProjectPaths`, and workflow DTOs define current variant IDs,
  setup paths and user-visible data. Existing root-level intent/profile remain the
  primary legacy narration. Additional narration setup is in `variants/<id>`.
- `ttsforge/application/library.py`: project candidate detection recognizes root-level
  TTSForge files and a `variants` directory; library summaries include narration views,
  not specialist-derived execution state.
- `ttsforge/readio_backend.py`: the only TTSForge/Readio integration seam.
  `ReadioBackend.load_setup/save_setup/request_from_intent/inspect/render/list_variants`
  maps public Readio objects to application DTOs. It also exposes
  `inspect_audio_storage/plan_audio_cleanup/execute_audio_cleanup` through Readio's
  instance API.
- `ttsforge/server/app.py` and `ttsforge/server/models.py`: existing authenticated HTTP
  endpoints list/create/inspect/delete narrations and preflight/submit render jobs. Job
  work uses shared application services. Existing endpoint payloads do not define
  separate resume, re-export or rebuild operations. Progress adapters are
  `ttsforge/application/events.py`, `ttsforge/cli/progress.py`, and
  `ttsforge/server/jobs.py`.

## Specialist contracts inspected

- Readio public gateway: `readio.api.Readio.inspect`, `render`, `status`,
  `inspect_audio_storage`, and `plan_audio_cleanup`; public request/status models live
  in `readio/api/types.py`. `readio/render_workflow.py` plans and executes the workflow.
  `readio/retention.py` provides receipt verification, revision-bound cleanup plans and
  a workflow lock. Readio integrations in
  `readio/integrations/{voicerender,audiocompose,audioexport}.py` delegate to specialist
  packages.
- VoiceRender: `voicerender/bundle_render_inspect.py` and `audio_artifacts.py` inspect
  and prune registered, verified outputs; `storage.py:verified_wav` validates WAV
  artifacts.
- AudioCompose: `audiocompose/variants.py` inspects composition;
  `audiocompose/retention.py` prunes owner-registered composition artifacts.
- AudioExport: `audioexport/bundle_inspection.py:inspect_bundle_export`,
  `bundle.py:export_bundle`, and `pipeline.py:exclusive_export_lock` own export
  inspection/publication and output locking. Readio's adapter exposes strict input
  inspection and an explicit final-receipt path that skips verification of composed
  inputs only where the public contract supports it.
- `docs/audio-retention-source-map.md` already records the retention ownership/safety
  matrix. Its status claims must be checked against current package source and supported
  package versions during implementation. Do not copy earlier historical gaps over newer
  contract evidence.

## Existing test coverage

Relevant files are `tests/test_application_narrations.py`,
`tests/test_application_service.py`, `tests/test_application_conversion.py`,
`tests/test_cli_app.py`, `tests/test_readio_backend.py`,
`tests/test_readio_api_contract.py`, `tests/test_audio_retention.py`,
`tests/test_cli_storage.py`, `tests/test_server_api.py`, and server/job contract tests.
They cover deterministic identity, setup separation, basic output name collisions,
malformed/incomplete setup inventory, existing narration commands, basic retention
preference and Readio delegation. They do not establish all brief cases, notably
ordinary-convert variant discovery, no-commit cancellation,
sidecar/case-insensitive/concurrent output reservation, complete specialist status
mapping, or all variant action semantics.

## Pre-change verification

Commands were run through Taskledger implementation command wrappers where supported:

| Command                             | Result                                                                                                                                                                                                                                                               |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pytest -q`                         | Passed: 569 passed, 2 skipped in 56.66s (`check-0001`).                                                                                                                                                                                                              |
| Editable package/version inspection | Passed (`check-0002`).                                                                                                                                                                                                                                               |
| `ruff check .`                      | Passed (`check-0003`).                                                                                                                                                                                                                                               |
| `mypy ttsforge`                     | Failed with 91 existing diagnostics across 13 files (`check-0004`), including `application/narrations.py`, `readio_backend.py`, server, CLI and progress modules. Do not attribute all baseline errors to this task; compare changed-file diagnostics after changes. |
| `python -m build`                   | Passed (`check-0005`), producing dynamic version `0.5.5.dev6+gc6a9bcf0f`. Setuptools emitted existing license metadata deprecation warnings.                                                                                                                         |

## Audit implications

The repository already has an additional-narration service, CLI subcommands, HTTP
routes, Readio workflow reuse and retention APIs. The task should extend these rather
than create a parallel engine or server. The largest verified UX gap is ordinary
`convert` discovery/action selection. Other material checks include committed-draft
timing, baseline selection/inheritance, full narration identity, specialist state/status
truth, safe output and sidecar collision handling, and actual API version floor support.
The local sibling contracts are available for inspection, but index installation and
clean-environment compatibility still need explicit verification.
