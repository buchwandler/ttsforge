# TTSForge documentation

TTSForge turns DRM-free EPUB ebooks into chaptered M4B audiobooks. It helps select
chapters, language, and an available speech voice, then delegates workflow planning and
rendering to Readio. The base install can inspect EPUBs; synthesis needs a separately
installed engine integration, its inference backend, and local audio tools. See
[Installation](installation.md) before converting.

The supported product interfaces are the CLI and the local HTTP API for Studio. The
server is optional. See the [server guide](server.md) and
[Studio API reference](studio-api.md).

The current source checkout requires Readio `>=0.6.16,<0.7`; the TTSForge base remains
provider-neutral. The tested Kokoro CPU route uses Readio's `readio[kokoro]` integration
plus `onnxvoice[cpu]`; model downloads and licenses remain separate. See
[Installation](installation.md) for the verified route and its platform limits.

```{toctree}
:maxdepth: 2
:caption: User Guide

installation
runtime-worker-protocol
migration-readio
Historical migration notes <migration-v0.4>
quickstart
cli
troubleshooting
voices
audio-retention
server
projects
configuration
ssmd
filename_templates
testing
architecture
adr/0001-runtime-and-worker-protocol-audit
application-architecture
changelog
Documentation sources <README>
Maintainer adoption checklist <maintainer-adoption-checklist>
```

```{toctree}
:hidden:

Audio retention source map <audio-retention-source-map>
Audiobook variant source map <audiobook-variant-source-map>
Adoption implementation evidence <adoption-implementation-evidence>
```

```{toctree}
:maxdepth: 2
:caption: API Reference

api/index
studio-api
```

## Workflow overview

```bash
ttsforge list novel.epub
ttsforge convert novel.epub
ttsforge status novel.ttsforge
```

The default project is `novel.ttsforge/` beside the source, and the default final output
is `novel.m4b`. The project stores saved setup for retry. Readio owns workflow state,
reuse decisions, and rendering. TTSForge does not duplicate Readio's internal project
schema or engine implementation.

See the [Readio API guide](https://github.com/buchwandler/readio/blob/main/docs/api.md)
for the public integration boundary.

## License

TTSForge is released under the MIT License.
