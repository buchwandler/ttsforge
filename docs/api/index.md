# Python API boundary

TTSForge supports the command line and the local HTTP API used by TTSForge Studio as
product interfaces. Its application services, adapter, and models are implementation
details, not a separate supported Python project or synthesis API.

The versioned Studio contract is documented in the
[Studio API reference](../studio-api.md); the [OpenAPI 3.1 schema](openapi-v1.json) is
checked in with the source documentation.

The Studio library endpoints expose project discovery and summaries. The TTSForge
audiobook Skill and its CLI, project, narration, and QC references are packaged with the
distribution.

Python integrations should use Readio's public `readio.api` workflow gateway. TTSForge
requires Readio `>=0.6.15,<0.7` and uses typed source inspection, render-intent helpers,
engine discovery, workflow inspection, rendering, and normalized engine-model inventory
and lifecycle APIs.

## Inspect and render a saved intent

A TTSForge project contains a Readio render intent. A direct Readio integration can load
it, build the canonical request, inspect the proposed workflow, and render through the
same gateway:

```python
from pathlib import Path

from readio.api import Readio, load_render_intent

project = Path("novel.ttsforge")
readio = Readio()
intent = load_render_intent(project / "render.readio.toml")
request = readio.request_from_intent(intent)

plan = readio.inspect(request)
for step in plan.steps:
    print(step.stage, step.action, step.reason)

result = readio.render(request)
print(result.output)
```

`Readio.inspect()` is the read-only workflow preflight. `Readio.render()` executes the
request and emits public `WorkflowEvent` progress through its callback when one is
provided. Request options, output ownership, and workflow-stage semantics belong to
Readio.

## TTSForge integration boundary

Production TTSForge code imports Readio only through `readio.api`. The adapter
translates TTSForge's audiobook choices to Readio request types and maps normalized
workflow events and errors for CLI presentation. It does not call specialist packages
directly or reproduce Readio's workflow-state decisions.

The adapter delegates storage inspection and cleanup planning to Readio's public
`Readio.inspect_audio_storage()` and `Readio.plan_audio_cleanup()` methods. Cleanup
execution uses Readio's public `execute_cleanup()` function; TTSForge does not delete
specialist-owned files itself.

Use the [Readio API guide](https://github.com/buchwandler/readio/blob/main/docs/api.md)
and [project guide](https://github.com/buchwandler/readio/blob/main/docs/projects.md)
for the complete public contract. See [Installation](../installation.md) for the
dependency floor and development setup.

## CLI addon contract

Optional CLI addons register in the `ttsforge.addons` entry-point group. The entry-point
name is the command name, and its callable returns a `ttsforge.addons.AddonRegistration`
containing the supported `api_version` and a Typer application. TTSForge loads an addon
only after the user selects its command. Duplicate command names and unsupported API
versions fail with an actionable error. Installed addons are trusted Python code;
TTSForge does not install plugins automatically.

For conversion, addons should use the documented TTSForge CLI rather than importing
application services or Readio adapters. Run
`python -m ttsforge convert SOURCE --project PROJECT` with an argument array and
`shell=False`. Inherit stdin, stdout, and stderr when using the normal interactive
setup. The core CLI owns narration prompts, workflow planning, render/export
verification, and cleanup.

Pass a distinct explicit `--project` directory for each source and audio-affecting
narration configuration. Reuse that project directory to resume its saved setup. Use the
core-supported conversion options for output and narration settings. For prompt-free
automation, pass explicit setup values and `--non-interactive`, or use `--json` when a
structured result is needed. The core process exit status and its JSON result are
authoritative. Do not mark an edition complete based only on progress output or
output-file existence.

```python
import subprocess
import sys

subprocess.run(
    [
        sys.executable,
        "-m",
        "ttsforge",
        "convert",
        "book.epub",
        "--project",
        "projects/book-en",
    ],
    check=True,
    shell=False,
)
```
