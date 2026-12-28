# Troubleshooting

## Optional TTSForge Library addon

`ttsforge library` is provided by the separate `ttsforge-library` package. If the host
reports that no addon is installed, install the addon into the same environment as
TTSForge. With uv, use `uv tool install ttsforge --with ttsforge-library`. For conversion
support, use `uv tool install ttsforge --with 'ttsforge-library[conversion]'`. Separate
isolated tool environments cannot share entry points; the standalone `ttsforge-library`
command does not require the host.

If the host reports duplicate registrations, remove duplicate addon installations from
that environment. If it reports an addon API version mismatch, install compatible host
and addon releases. Do not bypass the compatibility check. See the
See the [TTSForge Library guide](https://github.com/buchwandler/ttsforge-library) for
addon details. Read the [host addon contract](api/index.md#cli-addon-contract) for the
registration and compatibility rules.

## No synthesis engine appears

`ttsforge list` can inspect an EPUB with the base package. Rendering needs a Readio
engine integration and its inference backend installed in the same Python environment as
TTSForge. Use the verified installation route in [Installation](installation.md), then
check what Readio exposes:

```sh
python -m pip show ttsforge readio voicerender

ttsforge engines
```

On source builds that include the audiobook doctor, `ttsforge doctor` can summarize
engine, engine-backend, target, voice, model-resource, FFmpeg, and FFprobe observations.
It is offline and read-only; `ready` is not synthesis verification, and `unknown` means
the available inventory could not establish readiness. Published TTSForge 0.5.4 does not
include this command.

For Kokoro CPU, an installed `readio[kokoro]` adapter alone is not enough. If
source-branch `ttsforge doctor` reports that ONNX Runtime is missing, install
`onnxvoice[cpu]` in the same environment. The tested English setup also installed
`en_core_web_sm` with `python -m spacy download en_core_web_sm`. Model and voice assets
are still separate and may be downloaded on first render; the doctor does not load or
verify them. If `ttsforge engines` does not show an integration, check that you
activated the environment where TTSForge, Readio, and backend packages were installed.
Do not install an engine into a different global Python. TTSForge does not silently
select a different voice or backend.

## FFmpeg or FFprobe is missing

Rendering needs both executables on `PATH`:

```sh
ffmpeg -version
ffprobe -version
```

If either command is unavailable, install an FFmpeg distribution using the official
[FFmpeg download page](https://ffmpeg.org/download.html) and your operating-system
instructions, then open a new shell and repeat both checks. TTSForge does not install
system packages. Do not use `sudo pip` or remove project files to repair PATH.

## Python or operating system compatibility

TTSForge requires Python 3.10 or newer. Check the interpreter used by the active
environment with:

```sh
python --version
python -c "import sys; print(sys.executable)"
```

A Python version requirement is not a promise that every OS, architecture, accelerator,
engine, or target is supported. Check the selected Readio integration's installation
requirements. If an engine has no compatible distribution for your platform, choose only
another integration you have independently verified; TTSForge does not switch backends
automatically.

## First model download or offline use

The Python integration and its model assets are separate. A first synthesis may need to
download model files, and may need internet access even though synthesis runs locally
after setup. Allow the engine to finish its documented download and check its
model/voice licenses. No TTSForge diagnostic downloads or installs a model. If the
required files are already available, use the integration's documented offline behavior;
do not assume all engines or models work offline.

## Output already exists

TTSForge protects an existing output. Choose a new path with `--output`, or explicitly
authorize replacement with `--replace-output`:

```sh
ttsforge convert novel.epub --output ./audio/novel-new.m4b
```

`--rebuild-from STAGE` and `--replace-output` have separate effects. Do not delete the
project directory to work around an output warning.

## Retry using saved setup

TTSForge saves the completed setup before it starts rendering. After correcting a
missing prerequisite, rerun the same conversion with the same EPUB and project path. The
saved chapter and voice setup can be reused. For a different chapter scope, use a
separate `--project` path or start with `--fresh`; an existing project's saved scope is
not silently replaced.

## More help

Run `ttsforge COMMAND --help` for the installed build. See the
[installation guide](installation.md), [quick start](quickstart.md), and
[CLI reference](cli.md). If a reproducible issue remains, include your Python version,
OS, `ttsforge --version`, the relevant command, and its non-sensitive output when
[opening an issue](https://github.com/buchwandler/ttsforge/issues). Do not include
private book contents, access tokens, or credential-bearing URLs.
