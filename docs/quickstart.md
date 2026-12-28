# Quick start

This walkthrough assumes the recommended installation in
[Installation](installation.md): TTSForge, Readio's Kokoro integration, the ONNX CPU
backend, and FFmpeg with FFprobe in the same environment. The tested English
first-render setup also installed spaCy's `en_core_web_sm` model. The base-only install
can inspect EPUBs but cannot synthesize speech.

When using the current source branch, you can run `ttsforge doctor` before conversion to
inspect render prerequisites offline. It does not load models or verify synthesis. The
command is not in the latest published TTSForge 0.5.4 package; use `ttsforge engines`
and the normal conversion preflight with that release. See the [CLI reference](cli.md)
for the check contract.

## Inspect and convert

Inspect an EPUB without creating a project:

```bash
ttsforge list novel.epub
ttsforge info novel.epub
```

Convert it to the default chaptered M4B:

```bash
ttsforge convert novel.epub
```

In an interactive terminal, TTSForge displays the chapter inventory, prompts for missing
chapter and voice setup, shows a read-only workflow preflight, and asks for confirmation
before rendering. The selected setup is saved so a failed render can be retried. The
default project is `novel.ttsforge/` beside the EPUB and the default output is
`novel.m4b`.

## Select chapters and language

Chapter selectors are 1-based, ranges are inclusive, and comma-separated selections are
supported. Examples include `all`, `4`, `2-7`, and `1,3,8-10`. An open-ended range such
as `5-` closes against the inspected book.

```bash
ttsforge convert novel.epub --chapters 1-5 --language en-US
```

The chapter selection is saved in the project. Reusing the project without `--chapters`
keeps that saved selection. Use a different `--project` path or `--fresh` to start
another project with a different chapter scope.

## Choose an engine, target, and voice

Discover the choices provided by the installed Readio integration:

```bash
ttsforge engines
ttsforge targets --engine kokoro --language en-US
ttsforge voices --engine kokoro --target v1.0 --language en-US
```

Use the actual target and voice identifiers printed by those commands. The interactive
converter can also guide you through available choices. Explicit settings can be
supplied when you know the identifiers:

```bash
ttsforge convert novel.epub --engine kokoro --target v1.0 --voice af_heart
```

The identifiers above are an example for the documented Kokoro integration and may not
be runnable on every platform or installed version. Catalog discovery is not end-to-end
synthesis certification. See [Engines, targets, and voices](voices.md).

## Output and safe reruns

Set another output path with `--output`:

```bash
ttsforge convert novel.epub --output ./audio/novel.m4b
```

An existing output is not replaced unless `--replace-output` is supplied.
`--rebuild-from STAGE` requests a workflow rebuild; it does not authorize replacing an
output. After setup has been saved, re-run the same conversion to retry. TTSForge reuses
compatible completed work through Readio and reports when required retained audio is
unavailable.

## Additional narrations and preview

Create another voice setup after the initial project is ready:

```bash
ttsforge narration create novel.ttsforge --name "Second narrator" \
  --engine kokoro --target v1.0 --voice af_heart

ttsforge narration list novel.ttsforge
ttsforge narration render novel.ttsforge NARRATION_ID
```

Use the narration ID returned by the command. The source, chapter selection, and shared
book preparation remain in the project. The deprecated `convert --new-variant` adapter
remains for compatibility; new work should use narration commands.

Preview short user-provided text with a saved narration:

```bash
ttsforge preview novel.ttsforge --narration NARRATION_ID \
  --text "A short passage you wrote." --output preview.wav
```

## Automation

`--non-interactive` disables prompts and uses saved setup and Readio defaults. Provide
any settings that cannot be resolved from the saved project or defaults. `--json` also
disables prompts and emits structured output. See the [CLI reference](cli.md) for exact
options.
