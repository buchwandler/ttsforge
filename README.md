[![PyPI version](https://img.shields.io/pypi/v/ttsforge)](https://pypi.org/project/ttsforge/)
![Supported Python](https://img.shields.io/pypi/pyversions/ttsforge)
[![Tests](https://github.com/buchwandler/ttsforge/actions/workflows/tests.yml/badge.svg)](https://github.com/buchwandler/ttsforge/actions/workflows/tests.yml)

# TTSForge

Turn your DRM-free EPUB ebooks into chaptered M4B audiobooks you can listen to on your
own devices. Choose from supported text-to-speech voices, including local synthesis when
a local engine is installed. TTSForge is free and open-source software with no TTSForge
subscription.

[Installation](https://github.com/buchwandler/ttsforge/blob/main/docs/installation.md) ·
[Quick start](https://github.com/buchwandler/ttsforge/blob/main/docs/quickstart.md) ·
[Voices](https://github.com/buchwandler/ttsforge/blob/main/docs/voices.md) ·
[Troubleshooting](https://github.com/buchwandler/ttsforge/blob/main/docs/troubleshooting.md)

## From EPUB to audiobook

TTSForge inspects a DRM-free EPUB, lets you choose chapters and speech settings, shows a
workflow preflight, then renders a chaptered M4B. Your project saves its setup so you
can retry a failed render or create another narration without repeating shared book
preparation. The default output is next to the EPUB.

## Quick start

The base package can inspect books. Rendering needs a Readio synthesis integration, its
inference backend and model assets, plus FFmpeg and FFprobe. The tested Kokoro CPU route
and operating-system notes are in the
[installation guide](https://github.com/buchwandler/ttsforge/blob/main/docs/installation.md).

```bash
python -m pip install --upgrade pip
python -m pip install ttsforge "readio[kokoro]" "onnxvoice[cpu]"
```

Install FFmpeg separately and ensure both `ffmpeg` and `ffprobe` are on `PATH`. The
tested Linux CPU route also needs the English spaCy model `en_core_web_sm`, installed
with `python -m spacy download en_core_web_sm`.

The first render may download several hundred megabytes of model, voice, and
pronunciation assets to local cache. Internet access may be needed. Engine, voice, and
model licenses are separate from TTSForge's MIT license. The two-chapter CPU workflow
was verified on Linux x86_64 with Python 3.13; other platforms, accelerators, targets,
and voices are not certified.

Inspect an EPUB and then convert it:

```bash
ttsforge list novel.epub
ttsforge convert novel.epub
```

The interactive converter helps choose chapters and an available engine, target, and
voice, then confirms its preflight before rendering. It saves the selected setup for
retry. The output is `novel.m4b` by default. For inspection only, install just
`ttsforge` and run `ttsforge list novel.epub`; that base install does not provide speech
synthesis. The source branch also includes `ttsforge doctor` for offline
render-prerequisite checks. It does not load models or verify synthesis, and it is not
included in the published TTSForge 0.5.4 package. See the
[CLI reference](https://github.com/buchwandler/ttsforge/blob/main/docs/cli.md) for its
scope.

## Optional TTSForge Library addon

TTSForge Library is a separate, optional package for ebook catalogue sync, search,
downloads, and audiobook integration. Install it into the same environment as TTSForge
to enable `ttsforge library`:

```sh
uv tool install ttsforge --with ttsforge-library
```

For audiobook conversion through the addon, install its conversion extra instead:

```sh
uv tool install ttsforge --with 'ttsforge-library[conversion]'
```

Separate isolated tool environments do not share addon entry points. The standalone
`ttsforge-library` command remains usable without the TTSForge host. See the [installation
and user guide](https://github.com/buchwandler/ttsforge-library). Its documentation covers
library commands and catalogue behavior.

## What happens

1. Inspect the EPUB's title, author, and chapters.
2. Select chapters and language, then choose an engine, target, and voice available in
   your environment.
3. Review the preflight and confirm rendering.
4. Find the chaptered M4B beside the book, or use `--output` to choose another path.
5. Re-run with the saved setup, or use narration commands for an additional voice setup.

## Why TTSForge

- Use a local synthesis engine when one is installed and selected.
- Reuse book preparation and saved settings across retries and narrations.
- Select chapters, choose speech voices, and adjust pronunciation and pauses through
  supported settings.
- Keep intermediate audio according to an explicit retention policy.
- Inspect and confirm workflow readiness before rendering; TTSForge does not silently
  replace an existing audiobook.

TTSForge does not remove DRM, bundle every speech engine, or promise that every voice or
model is freely licensed. It does not certify universal GPU or platform support. Model
and voice downloads may require internet access and have their own licensing terms.

## Example command output

This short original sample is generated by the repository's
[small EPUB script](https://github.com/buchwandler/ttsforge/blob/main/examples/create_sample_epub.py).
The transcript below is from running the installed CLI against that fixture; it is not
an audiobook performance claim.

```text
$ python examples/create_sample_epub.py /tmp/ttsforge-sample.epub
Created original two-chapter EPUB: /tmp/ttsforge-sample.epub
$ ttsforge list /tmp/ttsforge-sample.epub
┏━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ # ┃ Title                ┃ Characters ┃
┡━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━┩
│ 1 │ The First Window     │ 138        │
│ 2 │ A Light Kept Burning │ 137        │
└───┴──────────────────────┴────────────┘
```

The example contains original text written for this repository. No generated audio clip
is included because model and voice redistribution rights have not been established.

## Advanced workflows

Use `ttsforge narration create`, `list`, and `render` for additional narrations.
`preview` can synthesize a short text excerpt with a saved narration. The older
`convert --new-variant` option remains as a deprecated compatibility adapter; new work
should use narration commands. See the
[CLI reference](https://github.com/buchwandler/ttsforge/blob/main/docs/cli.md),
[projects guide](https://github.com/buchwandler/ttsforge/blob/main/docs/projects.md),
and
[audio retention guide](https://github.com/buchwandler/ttsforge/blob/main/docs/audio-retention.md).

## Documentation and support

- [Installation](https://github.com/buchwandler/ttsforge/blob/main/docs/installation.md)
- [Quick start](https://github.com/buchwandler/ttsforge/blob/main/docs/quickstart.md)
- [Engine and voice discovery](https://github.com/buchwandler/ttsforge/blob/main/docs/voices.md)
- [Troubleshooting](https://github.com/buchwandler/ttsforge/blob/main/docs/troubleshooting.md)
- [CLI reference](https://github.com/buchwandler/ttsforge/blob/main/docs/cli.md)
- [Examples](https://github.com/buchwandler/ttsforge/blob/main/examples/README.md)
- [Migration guide](https://github.com/buchwandler/ttsforge/blob/main/docs/migration-readio.md)
- [Report an issue](https://github.com/buchwandler/ttsforge/issues)
- [MIT license](https://github.com/buchwandler/ttsforge/blob/main/LICENSE)

## Architecture

TTSForge owns the audiobook-facing CLI, setup, and project workflow. It delegates
synthesis and rendering to Readio's public workflow API. Readio and the selected engine,
voice, and model keep their own installation requirements and licenses. Python
integrations that need Readio workflow APIs should use `readio.api` directly, as
described in the
[API boundary](https://github.com/buchwandler/ttsforge/blob/main/docs/api/index.md).
