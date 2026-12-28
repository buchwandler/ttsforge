# Installation

TTSForge turns DRM-free EPUBs into chaptered M4B audiobooks. It supports Python 3.10 or
newer. The core package is provider-neutral and can inspect EPUBs without a speech
engine. Rendering needs a compatible Readio engine integration and FFmpeg tools.

## Requirements

- Python 3.10 or newer.
- A DRM-free EPUB file.
- For rendering, `ffmpeg` and `ffprobe` available on `PATH`.
- For synthesis, a Readio engine integration installed in the same Python environment as
  TTSForge. The integration or model may need internet access for an initial download.
  Follow the selected engine, voice, and model's own license terms.

TTSForge does not install system packages or choose another voice or backend when a
prerequisite is missing. Hardware and platform support depend on the selected
integration.

## Recommended pip installation

Create a virtual environment and activate it. Commands differ by shell.

POSIX shell:

```sh
python3 -m venv .venv
. .venv/bin/activate
```

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install TTSForge, the verified Readio Kokoro integration, and the CPU inference backend
into the same environment:

```sh
python -m pip install --upgrade pip
python -m pip install ttsforge "readio[kokoro]" "onnxvoice[cpu]"
python -m spacy download en_core_web_sm
```

Readio 0.6.16 publishes the `kokoro` extra, which installs VoiceRender's Kokoro
integration. It does not install ONNX Runtime. The tested Linux CPU route therefore also
installs `onnxvoice[cpu]` in the same environment. TTSForge does not add the Kokoro
integration extra or ONNX Runtime to its base dependencies; the provider-neutral base
stays unchanged.

The English first-render test used spaCy's separate `en_core_web_sm` model, installed
above. The first render populated several hundred megabytes of local model, voice, and
pronunciation assets for this target; sizes and licenses vary.

A two-chapter local CPU conversion using Kokoro target `v1.0` and voice `af_heart` was
verified on Linux x86_64 with Python 3.13.17, Readio 0.6.16, VoiceRender 0.2.19,
PyKokoro 0.10.16, ONNX Runtime 1.32.0, and FFmpeg/FFprobe. `ffprobe` confirmed both
chapter titles. This does not certify other platforms, accelerators, targets, or voices.

Verify the installed packages and the FFmpeg tools:

```sh
python -m pip show ttsforge readio voicerender pykokoro onnxvoice onnxruntime spacy en-core-web-sm
ffmpeg -version
ffprobe -version
```

Official FFmpeg download and build instructions: <https://ffmpeg.org/download.html>.
Install a distribution that provides both commands; TTSForge does not install FFmpeg.
Use the vendor or operating-system package instructions for your platform. Avoid
`sudo pip`, automatic system package installation, and shell-piped installers.

The current source branch includes the separate, read-only audiobook readiness command
`ttsforge doctor`. It uses local offline inventory and never loads a model, downloads
resources, or runs synthesis; a `ready` result is not end-to-end rendering
certification. This command is absent from the latest published TTSForge package, PyPI
0.5.4. For that release, inspect available engines with `ttsforge engines` and use the
normal conversion preflight; see the [CLI reference](cli.md) for the distinction.

## Inspection-only installation

For EPUB inspection without synthesis:

```sh
python -m pip install ttsforge
ttsforge list novel.epub
```

The base package does not install an engine. `ttsforge convert` needs the additional
rendering prerequisites above.

## Existing environments and uv

If using an existing virtual environment, use its `python -m pip` for TTSForge and both
optional packages. For uv 0.11.21 or newer, the tested package-resolution route is
`uv tool install ttsforge --with 'readio[kokoro]' --with 'onnxvoice[cpu]'`. To replace
an existing tool installation, add `--force` to that command. The English spaCy model
remains a separate data install. `uv` is optional for ordinary pip installation and
conversion.

## Optional TTSForge Library addon

The library addon is a separate package. Install it in the same environment as TTSForge
so the host can discover its entry point:

```sh
uv tool install ttsforge --with ttsforge-library
```

For conversion integration, install the addon conversion extra:

```sh
uv tool install ttsforge --with 'ttsforge-library[conversion]'
```

In an existing virtual environment, use that environment's Python:

```sh
python -m pip install ttsforge ttsforge-library
# Or, when using the conversion adapter:
python -m pip install ttsforge 'ttsforge-library[conversion]'
```

The library addon independently declares host addon API version 1. Its conversion extra
requires `ttsforge>=0.5.4,<0.6`; the host rejects an incompatible declared API version
rather than silently overriding it. Check the installed integration with
`ttsforge library --help` and `ttsforge library sync --help` verify the installed
integration. Library synchronization is an explicit provider operation and may use the
network. The standalone `ttsforge-library` command remains available without the host.
See the [TTSForge Library guide](https://github.com/buchwandler/ttsforge-library).
Its documentation covers the menu, providers, sync, and conversion behavior.

## Optional server

The HTTP API is distributed as the `ttsforge-server` addon and does not install a frontend. Install it separately in the same Python environment:

```sh
python -m pip install ttsforge-server
```

This does not install a synthesis engine. See the [server guide](server.md) and [Studio API reference](studio-api.md).

## Development installation

For local development, use a Readio checkout that satisfies the dependency floor in
`pyproject.toml`:

```sh
python -m venv .venv
. .venv/bin/activate                 # Windows: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ../readio -e ".[dev]"
```

The local Readio checkout must provide the declared public API. Installing an older
checkout editable does not satisfy the dependency contract.

## Troubleshooting

See [Troubleshooting](troubleshooting.md) for missing engines or FFmpeg tools,
unsupported Python/platform combinations, first model downloads, existing output
protection, and retrying a saved setup.

## Further checks

```sh
ttsforge --help
ttsforge engines
ttsforge list novel.epub
ttsforge convert novel.epub
```

The interactive converter guides setup, shows a preflight, and confirms before
rendering. It saves the setup before synthesis so a failed run can be retried. See
[Quick start](quickstart.md), [Voices](voices.md), and [CLI reference](cli.md).
