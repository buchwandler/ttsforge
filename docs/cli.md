# CLI reference

TTSForge exposes a focused audiobook workflow over Readio's public API. Run
`ttsforge --help` or `ttsforge COMMAND --help` for the installed build. `--json` selects
structured output on supported commands, and `--debug` includes a traceback after an
error.

## `convert`

Inspect an EPUB, create or reuse its TTSForge project, inspect the workflow, then
render/export an M4B:

```bash
ttsforge convert novel.epub
```

| Option                          | Meaning                                                                                           |
| ------------------------------- | ------------------------------------------------------------------------------------------------- |
| `--project PATH`                | Project directory. Defaults to `<source-stem>.ttsforge` beside the EPUB.                          |
| `--chapters SELECTOR`           | Chapter selection for the book workflow, for example `1-5`, `1,3,5`, or `all`.                    |
| `-o, --output PATH`             | M4B output path; defaults to `<source-stem>.m4b`.                                                 |
| `--language LANG`               | Language used for the audiobook setup.                                                            |
| `--engine ENGINE`               | Readio synthesis engine.                                                                          |
| `--target TARGET`               | Runnable target exposed by the selected engine.                                                   |
| `--voice VOICE`                 | Voice selector supported by the selected target.                                                  |
| `--engine-option KEY=VALUE`     | Engine-specific option; repeatable. Use options exposed by Readio for that engine and target.     |
| `--lexicon SELECTOR`            | Add a named pronunciation lexicon; repeat to set source order.                                    |
| `--g2lex PATH`                  | Add a local G2Lex file; repeat to set source order.                                               |
| `--lexicon-data-policy VALUE`   | Select `auto` or `installed-only` lexicon data behavior.                                          |
| `--clear-pronunciation`         | Explicitly use an empty pronunciation selection instead of inheriting saved sources.              |
| `--speed FLOAT`                 | Speech speed in the range shown by help; the selected engine may impose stricter support.         |
| `--bitrate VALUE`               | M4B export bitrate.                                                                               |
| `--target-lufs FLOAT`           | Composition loudness target.                                                                      |
| `--title TEXT`, `--author TEXT` | Audiobook metadata overrides.                                                                     |
| `--cover PATH`                  | Cover image for the audiobook.                                                                    |
| `--offline` / `--refresh`       | Control Readio discovery/resource behavior for this request.                                      |
| `--rebuild-from STAGE`          | Ask Readio to rebuild from `convert`, `compile`, `render_plan`, `render`, `compose`, or `export`. |
| `--replace-output`              | Explicitly authorize replacing an existing M4B output.                                            |
| `--keep-audio POLICY`           | Choose `final`, `rendered`, or `all`; in interactive mode it sets the prompt default.             |
| `--dry-run`                     | Resolve setup and retention policy without rendering, cleanup, or saving a new choice.            |
| `--fresh`                       | Use a separate new TTSForge project directory. Does not replace output or force a rebuild.        |
| `--new-variant`                 | Deprecated compatibility adapter. Prefer the `narration` commands.                                |
| `-y, --yes`                     | Skip final confirmation only.                                                                     |
| `--non-interactive`             | Disable prompts; new variants require explicit engine and target selectors.                       |
| `--json`                        | Emit structured output without prompts or progress prose.                                         |
| `--debug`                       | Show a traceback after an error.                                                                  |

## `storage` and `clean`

See [Audio retention and cleanup](audio-retention.md) for policy behavior and safety
details. `ttsforge storage PROJECT` is read-only. `ttsforge clean PROJECT` uses the
saved retention policy or keeps all audio if no preference exists. Cleanup supports
`--dry-run`; actual deletion requires confirmation, which defaults to no. `--yes`
explicitly authorizes the cleanup plan. Manual cleanup never changes the saved
preference.

## Pronunciation sources

Pronunciation options are accepted by `convert` and `narration create`. They apply only
when the selected Readio engine or target advertises lexicon support. Repeat `--lexicon`
and `--g2lex` in the desired source order. Local G2Lex files are inspected by Readio and
remain local paths; TTSForge does not copy or rewrite them. Omit all pronunciation
options to preserve an existing selection. Use `--clear-pronunciation` to explicitly
remove inherited sources. `--lexicon-data-policy` can be used without changing source
order.

Discover and inspect supported named lexicons, validate a local G2Lex file, and report a
saved narration's effective stack:

```bash
ttsforge pronunciation list --engine ENGINE --language en-US --target TARGET
ttsforge pronunciation inspect SELECTOR --engine ENGINE --language en-US --target TARGET
ttsforge pronunciation inspect-file ./names.g2lex --engine ENGINE
ttsforge pronunciation stack novel.ttsforge --narration <narration-id>
```

Discovery and inspection accept `--offline`, `--refresh`,
`--preference auto|installed-only`, `--json`, and `--debug`. Stack inspection delegates
precedence and fallback reporting to Readio. Named source selectors are engine-specific;
TTSForge does not parse G2Lex files or synthesize a parallel pronunciation stack.

Chapter selectors are 1-based and ranges are inclusive. Use `all`, a number such as `4`,
a range such as `2-7`, or comma-separated combinations such as `1,3,8-10`. Open-ended
ranges such as `5-` are accepted and normalized to the inspected chapter count.

A new interactive project displays the chapter inventory and prompts for a selection
when `--chapters` is omitted. Press Enter to select `all`. Explicit `--chapters` skips
the prompt. Existing projects reuse their saved selector when the option is omitted, and
a different explicit selector is rejected. Use `--fresh` or pass a different project
path to create a project with a different chapter scope. `--non-interactive` and
`--json` never prompt; a new project defaults to `all`.

`--new-variant` is a deprecated compatibility adapter for creating and rendering an
additional narration. It inherits the base source, chapter scope, and preparation
settings, then selects an engine, target, and applicable voice. With `--non-interactive`
or `--json`, supply `--engine` and `--target`; supply `--voice` when the selected target
does not provide a default. It rejects `--fresh`, convert/compile rebuilds, and changes
to shared preparation settings. It does not enable `--replace-output`. JSON output
includes a structured warning; non-JSON output prints a deprecation warning.

Each additional narration keeps its own Readio intent and render profile below
`variants/<configuration-key>/`, while sharing the project's `book.ssmd-bundle/`. The
configuration key is TTSForge setup identity, not Readio's specialist render variant.
`info` lists valid and incomplete alternate setups; `status` continues to inspect the
root setup. TTSForge saves the resolved render intent and narrator profile before
rendering. A failed render can be retried with the saved setup. Readio owns preflight
decisions, stage reuse, and rendering. See [Projects and outputs](projects.md) for
persistence and precedence.

## `narration`

Use the narration commands to list, inspect, create, preflight, render, and delete saved
narrations in an existing TTSForge project:

```bash
ttsforge narration list novel.ttsforge
ttsforge narration create novel.ttsforge --name "Kokoro Heart" \
  --engine kokoro --target target-a --voice voice-a --baseline primary
ttsforge narration info novel.ttsforge <narration-id>
ttsforge narration preflight novel.ttsforge <narration-id> --rebuild-from export
ttsforge narration render novel.ttsforge <narration-id> --rebuild-from render --replace-output
ttsforge narration delete novel.ttsforge <narration-id>
```

Creation requires a saved primary setup. `--baseline ID` selects the narration whose
source, chapter selection, and shared preparation settings are inherited; it defaults to
`primary`. The stable narration ID identifies the synthesis configuration, while the
display name is persisted separately and used for the default output filename. Deleting
an additional narration removes only its TTSForge setup and keeps its rendered audio.

`preflight` and `render` accept `--rebuild-from STAGE` and `--replace-output`.
Rebuilding from `convert` or `compile` is rejected for an additional narration because
those stages are shared with the project. Export-only execution does not synthesize
missing audio; when Readio cannot verify the retained inputs, the request fails with an
explicit render-needed explanation. `--replace-output` authorizes final M4B replacement
independently of stage rebuilding. Rendering follows the retention policy resolved for
the saved narration setup.

Use `--json` on list, info, create, preflight, and render for structured output.

## `preview`

Synthesize explicit text with a saved narration and save the returned WAV to a path you
choose:

```bash
ttsforge preview novel.ttsforge \
  --narration <narration-id> \
  --text "The station lights went out one by one." \
  --output preview.wav
```

`--narration` defaults to `primary`. The command uses the narration's saved Readio
profile, does not render the full audiobook, and refuses to overwrite an existing
output. Preview audio stays in memory unless you request an output file. Chapter-derived
previews are unavailable until Readio exposes a public source excerpt API. Use `--json`
for audio metadata and the output path.

## `metadata`

Inspect and update project-wide audiobook metadata overrides:

```bash
ttsforge metadata show novel.ttsforge
ttsforge metadata set novel.ttsforge --title "Novel" --author "A. Writer" \
  --narrator "Reader" --year 2024 --cover cover.jpg
ttsforge metadata validate novel.ttsforge --json
```

`metadata set` accepts `--title`, `--subtitle`, `--author`, `--narrator`, `--series`,
`--series-number`, `--language`, `--publisher`, `--year`, and `--cover`. Overrides are
stored in the project as TTSForge-owned metadata, separate from Readio workflow state.
`metadata show` returns source metadata, saved overrides, and effective metadata.
Validation reports missing required fields as warnings and invalid values as errors.

## `chapters`

List chapter inventory, inspect the project's saved selection, or validate that a
requested selection matches the existing project scope:

```bash
ttsforge chapters list novel.epub --json
ttsforge chapters status novel.ttsforge --json
ttsforge chapters select novel.ttsforge 1-5 --json
```

`chapters select` does not change the project's saved selection. A different selection
requires a separate project path or `convert --fresh`. The top-level `list` command
remains available for source chapter inventory.

## `check`

Run TTSForge product-level checks for a saved project:

```bash
ttsforge check novel.ttsforge --json
ttsforge check novel.ttsforge --narration kokoro-heart
```

The report aggregates source, setup, metadata, chapter-selection, output-existence, and
Readio workflow findings. Exit codes are `0` when there are no error findings, `1` when
QC finds errors, and `2` for command or configuration failures. Deep M4B/audio QC is
reported as unknown until Readio exposes an authoritative public result; TTSForge does
not inspect specialist-owned artifacts.

## `list`

List the chapters discovered in a source EPUB without creating a project:

```bash
ttsforge list novel.epub
```

Supports `--json` and `--debug`.

## `info`

Show source metadata and any saved audiobook setup:

```bash
ttsforge info novel.epub
ttsforge info novel.epub --project novel.ttsforge
```

Supports `--project PATH`, `--json`, and `--debug`.

## `status`

Inspect the saved workflow for a source or project directory:

```bash
ttsforge status novel.ttsforge
```

The source argument is optional; `--project PATH` can select a project explicitly.
Supports `--json` and `--debug`.

## `projects`

Discover TTSForge project candidates below a collection root or inspect one directly:

```bash
ttsforge projects list ~/Audiobooks --json
ttsforge projects info ~/Audiobooks/Novel.ttsforge --json
```

Malformed and legacy candidates remain visible with an error. A `.ttsforge` suffix alone
does not establish project validity. JSON summaries include selected chapter counts,
narrations, outputs, QC state, and job activity.

## Discovery commands

```bash
ttsforge engines
ttsforge targets --engine ENGINE [--language LANG] [--offline] [--refresh]
ttsforge voices [--engine ENGINE] [--target TARGET] [--language LANG] [--offline] [--refresh]
```

`engines` lists engines exposed by Readio. `targets` requires an engine and lists its
runnable targets. `voices` lists voices available for the optional
engine/target/language filters. Discovery results depend on the installed Readio
integrations and local environment. All three commands support `--json` and `--debug`.

## `server` and legacy `serve`

Install the optional HTTP server addon in the same environment as TTSForge:

```bash
python -m pip install ttsforge-server
```

Start it through the core command or the standalone command:

```bash
export TTSFORGE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
ttsforge server start --port 8765 --state-dir ~/.local/state/ttsforge
# or: ttsforge-server start --port 8765 --state-dir ~/.local/state/ttsforge
```

The default host is `127.0.0.1`; non-loopback bind addresses are rejected. Use `--port 0` to request an ephemeral port. Startup writes one JSON `server.ready` record to stdout with the actual port and API version. Normal diagnostics go to stderr. Use repeatable `--allow-origin ORIGIN` options only for trusted browser origins. Wildcard origins are rejected.

During the transition, `ttsforge serve` and `python -m ttsforge.server` remain compatible wrappers when the addon is installed. See the [server guide](server.md) and [Studio API reference](studio-api.md).
`ttsforge server status` performs a bounded health probe. `ttsforge server doctor [--state-dir PATH] [--json]` checks local prerequisites without modifying server state. Status exits 0 when healthy, 1 for an unhealthy or unreachable server, and 2 for invalid configuration; doctor exits 1 when a required check fails.


## `doctor` (audiobook prerequisites)

```bash
ttsforge doctor [--engine ENGINE] [--target TARGET] [--language LANG] [--json] [--debug]
```

This source-branch command inspects local render prerequisites through offline,
read-only catalog and resource inventory. It does not prompt, access the network,
install or load models, create a project, or run synthesis. It reports EPUB inspection
readiness separately from render prerequisites. `ready` means the observed Readio
inventory reports prerequisites present; it is not a cache-content or model-load
verification, and a first render may still download model assets. It does not certify
that synthesis works. Missing or unknown required evidence exits 1, ready prerequisites
exit 0, and invalid selectors exit 2. `--target` requires `--engine`; `--language` is an
optional filter and no language is assumed by default. `--debug` requests a traceback
for an exception. `--json` emits the `ttsforge-audiobook-doctor` v1 report. `uv` and
accelerator observations are informational.

This command is not included in the latest published TTSForge 0.5.4 package. It is
separate from `ttsforge runtime doctor`, whose existing output contract is unchanged.

## `runtime` and `worker`

Inspect the installed runtime and start the machine-facing JSONL worker:

```bash
ttsforge runtime status --json
ttsforge runtime doctor --json
ttsforge runtime capabilities --json
ttsforge runtime verify --lock PATH --json
ttsforge worker --protocol jsonl
```

The runtime CLI currently provides `status`, `doctor`, `capabilities`, and `verify`. It
does not expose plan, lock, sync, or rollback commands. The worker uses stdin/stdout and
does not start an HTTP listener. See
[Runtime and worker protocol](runtime-worker-protocol.md) for schemas, frames, mutation
authorization, image limits, and Hub integration.

## Removed commands

The TTSForge 0.5 CLI focuses on `convert`, `narration`, `preview`, `metadata`,
`chapters`, `check`, `list`, `info`, `status`, `engines`, `targets`, `voices`, and
optional `serve`. Earlier root-level commands such as `plan`, `config`, `models`,
`formats`, and `ssmd` are not registered. Runtime diagnostics remain under
`ttsforge runtime`; the separate audiobook readiness `doctor` is documented above and is
available in the current source branch, not PyPI 0.5.4. The former backend-specific
`read`, `sample`, `demo`, `download`, and `phonemes` commands are also removed. See the
[migration guide](migration-readio.md).
