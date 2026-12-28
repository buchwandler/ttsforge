# Engines, targets, and voices

TTSForge does not ship a fixed voice list or its own synthesis engine. It presents
choices from Readio's public discovery API. Results depend on installed integrations,
local configuration, and the selected engine.

## Engine, target, and voice

- An **engine** is an installed Readio integration, such as Kokoro.
- A **target** is a runnable model or configuration exposed by that engine, such as
  Kokoro `v1.0`.
- A **voice** is an engine-specific speaker identifier accepted by a target, such as
  `af_heart`.

These identifiers are not interchangeable. Use the values returned by discovery for the
selected integration rather than assuming that a voice or target name works with another
engine.

## Discover available choices

```bash
ttsforge engines
ttsforge targets --engine kokoro --language en-US
ttsforge voices --engine kokoro --target v1.0 --language en-US
```

Those selectors show the documented Kokoro example. If a target is not listed in your
environment, use one of the actual engine and target values from `ttsforge engines` and
`ttsforge targets`. Do not infer availability from an installed Python distribution
alone.

`engines` lists integrations Readio exposes. `targets` reports target runtime
availability from the integration. A voice present in catalog data is not proof that its
model assets are installed or that synthesis has succeeded. Reference-only targets may
need user-provided reference audio and do not imply a named voice. Use `--offline` to
request offline discovery; `--refresh` requests updated discovery results where
supported. `--json` emits structured output.

## Use a discovered voice

The interactive converter can guide you through choices. To pin explicit selectors:

```bash
ttsforge convert novel.epub --engine kokoro --target v1.0 --voice af_heart
```

This is an example, not a universal platform or hardware recommendation. The target must
be available in the installed environment. A model may need to be downloaded before
first synthesis; TTSForge does not download it during catalog inspection. Check the
engine, voice, and model license terms separately.

See the [installation guide](installation.md) for a supported installation route and
[CLI reference](cli.md) for discovery options. The
[Readio API guide](https://github.com/buchwandler/readio/blob/main/docs/api.md)
describes the public catalog contract.
