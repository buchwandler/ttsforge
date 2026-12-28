# Maintainer adoption checklist

This is a proposal checklist only. No repository settings, issues, topics, branches, or
public content were changed by this task.

## Repository discoverability

Suggested GitHub description:

> Turn DRM-free EPUB ebooks into chaptered M4B audiobooks with supported TTS voices.
> Local synthesis when a local engine is selected.

Suggested repository topics: `audiobook`, `audiobook-generator`, `epub`,
`epub-to-audiobook`, `ebook`, `text-to-speech`, `tts`, `local-tts`, `m4b`,
`accessibility`, and `python`. Keep the Read the Docs homepage until a real product site
exists. Consider enabling Discussions and adding a beginner-friendly issue template only
if maintainers can maintain them.

## Public baseline observed

Observed 2026-12-27:

- GitHub repository API: 2 public stars. This is a point-in-time count.
- PyPI Stats API: 26 downloads for 2026-12-26 in the `without_mirrors` category.
  Download counts are package-file downloads, not unique users or active usage.
- Public repository traffic and unique-viewer counts were not available from the
  unauthenticated public API. No tracking code or analytics were added.

Sources: <https://api.github.com/repos/buchwandler/ttsforge> and
<https://pypistats.org/api/packages/ttsforge/overall?mirrors=false>.

## Review before changing settings

- Confirm the proposed description and topics with maintainers.
- Decide whether GitHub Discussions and an issue template have an owner.
- Keep README product claims aligned with actual package releases and tested platforms.
- Recheck stars and downloads on the date any public description is changed; never
  interpret downloads as people.
- Keep the repository homepage on Read the Docs while the project site is the
  documentation host.
