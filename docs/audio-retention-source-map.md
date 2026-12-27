# Audio retention source map

Initial audit snapshot for task-0066 across the five local `main` checkouts. The
original owner and dependency findings below are historical. The implementation status
and tested safety matrix at the end are current; this document does not authorize
deletion.

## Checkouts and dependency state

| Repository        | HEAD                            | Checked-out version evidence                                                                                                          | TTSForge declared lower bound             | Existing work                                                                                 |
| ----------------- | ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- | --------------------------------------------------------------------------------------------- |
| `../voicerender`  | `1e44c09` (`v0.2.18`)           | generated `_version.py`: `0.2.18`                                                                                                     | `>=0.2.17,<0.3`                           | clean at audit                                                                                |
| `../audiocompose` | `a81995e` (`v0.3.14`)           | generated `_version.py`: `0.3.14`                                                                                                     | transitive through Readio `>=0.3.14,<0.4` | clean at audit                                                                                |
| `../audioexport`  | `f4cc0b0` (`v0.1.9`)            | generated `_version.py`: `0.1.9`                                                                                                      | transitive through Readio `>=0.1.9,<0.2`  | clean at audit                                                                                |
| `../readio`       | `aea92f5` (`v0.6.15-dirty`)     | checkout is dirty; inspect its tracked edits before any changes                                                                       | `>=0.6.15,<0.7`                           | pre-existing modified workflow, integration, API, tests and untracked `uv.lock`; preserve all |
| TTSForge (`.`)    | `fc80119` (`v0.5.4-5-gfc80119`) | generated `_version.py` says `0.5.5.dev3+g97d8c0d3e.d19800101`; investigate version-generation mismatch before release metadata edits | n/a                                       | supplied brief and its Zone.Identifier are untracked user files; preserve                     |

The TTSForge `.venv` currently imports VoiceRender `0.2.17`, AudioCompose `0.3.14`,
AudioExport `0.1.8` and Readio `0.6.15`, not all current sibling checkout versions.
Package tests and integration must make their intended import source explicit; do not
assume installed builds contain sibling changes.

## Artifact ownership and cache contracts

### VoiceRender

- Owner implementation: `voicerender/renderplan_render.py`; bundle discovery and
  validation are integrated through `bundle_render_inspect.py` and related bundle
  modules.
- A render output root contains variant/unit directories. A unit's
  `render-manifest.toml` registers utterance WAV paths and SHA-256 identities; render
  diagnostics and preflight are separate lightweight artifacts.
  `_load_existing_artifacts` only reuses registered WAVs that pass `verified_wav`, so
  historical manifest completion does not establish physical availability.
- The synthesis cache defaults outside the output tree (sibling `.voicerender-cache`)
  and is keyed by render identity. It is not project-owned output and must never be
  retention-pruned. This cache can make a later output regeneration cheaper, but it does
  not make an absent registered output reusable as a downstream file.
- `renderplan_render` executes under `exclusive_render_lock(out)` for each unit output
  root. That lock does not by itself serialize project-wide cleanup across multiple unit
  roots or compose/export readers. Inventory and prune must use the same per-owner lock
  contract or a documented wider guard, revalidate manifest revision and safe path
  immediately before unlink, and retain manifest/provenance.

### AudioCompose

- Actual composition owner: `audiocompose/book.py` for book chapter WAVs and reports;
  `document.py` covers document composition. Bundle selection/inspection is in
  `variants.py`.
- Book output files are `<output-root>/<variant>/<chapter-id>.wav`;
  `compose-report.toml` records per-unit state and upstream render identities, while
  per-unit job/audiojob metadata and timing data are separate. Report and manifest
  ownership is meaningful; a WAV extension alone is not.
- Current inspection checks report identity and that completed output paths resolve to
  regular files, and checks current VoiceRender identity. The observed inspection path
  does not provide an independent pruned/available state contract. Report writing is
  atomic, but the package-wide source search found no inter-process book-composition
  lock. An owner lock and compatibility with concurrent composers/readers are unresolved
  prerequisites for deletion.
- Final WAV exports live in AudioExport output paths, not in this composed-intermediate
  ownership set, even when both use PCM WAV.

### AudioExport

- Book receipt/cache identity: `audioexport/audiobook.py`; read-only bundle inspection:
  `audioexport/bundle_inspection.py`; atomic export and output lock: `pipeline.py`.
- Current book cache manifests bind request ID, output checksum, source names/checksums,
  metadata/options, cover/resources, producer version and recorded FFmpeg/FFprobe
  versions. `_cached_result` verifies output is a regular file, its checksum matches,
  and request identity matches without invoking encoders.
- `inspect_bundle_export` deliberately avoids invoking FFmpeg/FFprobe, but book
  inspection first calls `book.resolve_book_export`, which currently resolves and
  validates composed chapter WAV inputs and uses their bytes in request identity. Thus
  the current API is not independent of pruned upstream WAVs. A missing WAV prevents
  proving the receipt even when the final output and sidecar are intact. The
  implementation must preserve existing identity checks while adding trustworthy
  recorded semantic upstream identity, and must fail closed for legacy receipts that do
  not contain enough evidence.
- Output operations already have a per-output lock in `audioexport/pipeline.py`. Do not
  reuse or weaken it as a render/compose cleanup lock.

## Orchestration and CLI

### Readio

- Main workflow planning and execution: `readio/render_workflow.py`; stage model and
  artifact references: `readio/workflow.py`; public service and API:
  `readio/api/service.py` and `readio/api`.
- The stage DAG is convert, compile, render-plan, render, compose, export. Readio
  inspects stages to decide execute/reuse/replace and exports through AudioExport's
  public `inspect_bundle_export` and `export_bundle` adapters.
- Current preflight composes specialist inspection. Since AudioExport's book inspection
  depends on composed WAVs, there is no final-first cached reuse after those inputs
  disappear. Readio has no observed retention policy, storage API or workflow-wide lock.
  A public typed policy and cleanup coordinator must revalidate receipt and owner
  revisions, protect active readers, preserve normal stage invalidation, and keep
  retention outside semantic request identity.
- The TTSForge checkout of Readio is already dirty in files that overlap the likely
  implementation surface (`readio/api/__init__.py`, `api/service.py`,
  `integrations/voicerender.py` and related tests). Review and preserve those user
  changes before edits; do not reset or overwrite them.

### TTSForge

- Interactive convert entry point: `ttsforge/cli/app.py:convert`; terminal policy:
  `ttsforge/cli/interaction.py`; conversion preparation:
  `ttsforge/application/conversion.py`; project setup persistence:
  `ttsforge/application/service.py` and backend interface.
- `--non-interactive` disables prompts. `--json` also disables interactive behavior
  through `resolve_interaction_mode`. `--yes` skips only the final
  `Create this audiobook?` confirmation; it is not the non-interactive switch. There is
  no convert `--dry-run` option in the current documented CLI.
- CLI does read-only `prepare_setup`, completes interactive selections, then
  `ConversionCoordinator.prepare` saves the setup, prepares any configured spaCy model,
  and runs preflight; the final confirmation occurs after that. To meet the brief,
  retention must be prompted on every interactive invocation, including cache hits,
  before expensive provisioning, and its preference must not be persisted on
  cancellation. Existing setup-saving timing is a separate current behavior and must not
  accidentally cause retention preference changes to leak through it.
- Primary project intent/profile are `render.readio.toml` and
  `narrator.renderprofile.toml`; additional narrations store intent/profile under
  `variants/<id>` while sharing the book bundle. Project-level policy ownership and a
  compatible atomic settings location must be chosen without polluting speech/render
  identities. A manual command must follow these variant/workspace ownership rules.
- Human run completion and JSON output are both centralized in `convert`; progress is
  adapted around Readio workflow events. Manual storage/clean commands should call the
  public Readio API, not implement filesystem deletion in the CLI.

## Initial audit gaps and fail-closed decisions (historical snapshot)

1. No owner-level retention inventory/prune API exists in the inspected public surfaces.
2. AudioCompose has no observed process-wide composition lock. Concurrent cleanup cannot
   be enabled until an owner-safe exclusion/revision protocol exists.
3. AudioExport's current book inspector requires composed WAVs to recompute source
   identity. Existing receipts cannot be presumed sufficient after pruning.
4. Readio has no final-first cleanup coordinator or workflow lock. Specialist locks
   alone do not prove absence of readers in another stage.
5. Rendered utterances are individually registered and checksum-validated; shared
   synthesis cache entries are separate and out of retention scope.
6. Variants share a bundle and source but own separate setup and stage variant paths.
   Partial selections must derive eligible files from a validated request/receipt and
   preserve all other unit IDs.
7. Until schema/provenance and compatible lock contracts are implemented and tested,
   unknown, missing, shared, legacy or changed artifacts must be retained. No recursive
   project deletion or glob-based pruning is acceptable.

## Post-audit implementation status and safety matrix

The specialist packages own inventory and deletion for their artifacts. VoiceRender
inventories selected, manifest-registered render outputs and prunes only paths whose
ownership and report revision still match. AudioCompose binds plans to compose-report
identity, serializes composition and pruning, and protects final outputs. AudioExport
verifies a final receipt independently of composed inputs only when Readio explicitly
enables `verify_composed_inputs=False`; strict input verification remains the default.
Readio coordinates specialist cleanup under a workflow lock and the AudioExport output
lock. It also exposes `Readio.inspect_audio_storage()` and `Readio.plan_audio_cleanup()`
for scoped requests. TTSForge uses those APIs instead of deleting paths directly.

TTSForge's `convert --keep-audio` policy is `final`, `rendered`, or `all`. Interactive
conversions ask on every invocation, including cached-output reuse. Confirmed choices
are saved atomically; cancellation and dry-run do not save a new choice.
`ttsforge storage` is read-only. `ttsforge clean` uses an explicit policy, the saved
policy, or `all`; it does not save a preference. It supports a read-only `--dry-run`,
and deletion requires confirmation unless `--yes` is explicit. `all` never plans
deletion. A verified final receipt plus selection-specific VoiceRender inspection is
required before Readio reuses outputs after pruning.

| Condition                                                                                                                        | Required behavior                                                                                                                                                             |
| -------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Final receipt missing, stale, or not independently verified                                                                      | Do not authorize intermediate cleanup; retain candidates and report why.                                                                                                      |
| Ownership record missing, artifact path unsafe, report revision changed, or owner inventory uncertain                            | Keep the affected artifact. Never fall back to extension scans or recursive deletion.                                                                                         |
| Readio workflow lock, owner lock, or AudioExport output lock cannot be established                                               | Fail closed and retain candidate audio.                                                                                                                                       |
| User declines cleanup confirmation                                                                                               | Do not execute the plan. Do not change the saved retention preference.                                                                                                        |
| `clean --dry-run` or conversion dry-run                                                                                          | Inspect or plan only. Do not execute cleanup and do not persist a new preference.                                                                                             |
| Policy is `all`                                                                                                                  | Keep all generated audio; no cleanup plan is executed.                                                                                                                        |
| Scope selects a narration, chapter range, or speech set                                                                          | Only owner-reported artifacts in that validated scope are eligible. Other variants and units remain untouched.                                                                |
| Cleanup has completed and intermediates are absent                                                                               | Reuse the final only when AudioExport verifies its receipt and VoiceRender confirms the selected intermediates are intentionally pruned; otherwise rebuild the missing stage. |
| Source documents, project configuration, final audio, shared synthesis cache, reports, manifests, receipts, plans, or provenance | These are not intermediate cleanup candidates and remain protected.                                                                                                           |

Regression coverage spans VoiceRender inventory/pruning, AudioCompose retention and
locking, AudioExport receipt verification, Readio cleanup/reuse, and TTSForge
CLI/backend workflows. Full package and local-source integration test evidence is
recorded in Taskledger task-0066. Package-index resolution still needs the required
Readio and AudioExport versions to be published before a clean lock can be generated.
