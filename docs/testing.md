# Testing and integration checks

TTSForge requires Readio `>=0.6.15,<0.7`. The public API contract test checks the
workflow gateway, catalog and engine-model inventory/lifecycle APIs, typed
render/workflow contracts, normalized errors, and progress types required by the
adapter.

For local development, use a Readio checkout that satisfies the declared dependency
floor and install both projects editable:

```bash
python -m pip install -e ../readio -e ".[dev]"
```

Run tests, lint, and type checking from the TTSForge checkout:

```bash
python -m pytest -q
ruff check .
mypy ttsforge
```

The test suite covers the public `readio.api` boundary, saved setup and retry behavior,
setup precedence and dependent-choice invalidation, chapter selection, workflow
delegation, progress and error presentation, CLI commands, packaging, and legacy-project
safety. `tests/test_readio_api_contract.py` identifies missing or incompatible Readio
APIs.

Pronunciation coverage includes ordered selections, offline and installed-only behavior,
omitted versus explicit empty defaults, per-role isolation, pinned file changes, managed
upload ownership and traversal protection, upload limits, immutable job snapshots, and
path redaction.

Pronunciation-focused checks can be run separately:

```bash
python -m pytest tests/test_application_catalog_service.py tests/test_application_setup.py tests/test_application_narrations.py tests/test_application_preview.py tests/test_readio_backend.py -q
python -m pytest tests/test_server_pronunciation.py tests/test_server_api.py tests/test_server_profiles.py tests/test_server_preview.py tests/test_server_auth.py tests/test_server_contract.py -q
python -m pytest tests/test_cli_app.py -q
```

The desktop contract must match `docs/api/openapi-v1.json`; verify its vendored schema,
generated TypeScript, and manifest with
`cd ../ttsforge-desktop && npm test && npm run check && npm run contract:check`.

## Practical acceptance checks

Before a package release, exercise a real conversion with Readio `>=0.6.15,<0.7` and a
supported engine integration:

1. Convert a fresh EPUB to the default M4B and verify the `.ttsforge/` intent, profile,
   and bundle paths.
2. Re-run the conversion and verify that Readio reports reusable work.
3. Cause a render/runtime failure after setup, then retry and verify that the saved
   setup is reused.
4. Verify that an existing output is not replaced without `--replace-output`.
5. Verify that `--rebuild-from` reaches Readio independently of output replacement.
6. Verify that a legacy TTSForge/Readio 0.4 project is rejected without mutation.


### Kitten target discovery

Use Python 3.10 through 3.12 and install KittenSynth into the same environment as TTSForge. The
current KittenSynth source requires OnnxVoice `>=0.2.18`:

```bash
python -m pip install -e ../kittensynth
ttsforge targets --engine kitten --language en-US --debug
```

Discovery should list seven targets, including the Kitten TTS 2 Pico, Nano, and Mini families.

Pronunciation integration smoke checks should include a real Readio profile with a
selected named lexicon and a valid G2Lex fixture. Mocked tests do not certify upstream
preflight or engine behavior. No valid G2Lex fixture is present in this checkout.

In the current environment, direct Kokoro `v1.0` synthesis with installed `lexhint`
passed. Profile-backed synthesis with pronunciation settings fails against the installed
Readio 0.6.15 distribution because it reads `binding.engine` while public RenderProfiles
store `binding.renderer`. A compatibility fix is present in the Readio checkout, but it
is not in the installed release. That fix must be released before profile, server, and
audiobook pronunciation flows can pass native end-to-end validation.
Kitten target discovery previously failed with OnnxVoice 0.2.17 because it rejected the current
Kitten TTS 2 catalog's `KITTEN2_TINY` runtime profile. OnnxVoice 0.2.18 is now published and
supports that profile. KittenSynth requires OnnxVoice `>=0.2.18`, and the TTSForge lock resolves
0.2.18. An isolated Python 3.12 environment built from the TTSForge and KittenSynth source
checkouts listed all seven targets.

The runtime and worker suite also covers strict runtime schemas and lock identities,
workspace-path rejection, JSONL negotiation and stdout isolation, cancellation,
authoritative render completion, and referenced-artifact hashing. These tests do not
certify a Docker build, real CPU conversion, GPU driver compatibility, or cross-machine
portability. The image workflow builds and scans CPU/CUDA definitions in CI; Docker and
`nvidia-smi` were unavailable in the implementation environment, so those checks remain
unverified locally.
