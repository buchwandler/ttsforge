---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: 0.5.5
kind: added
summary:
  Added configurable intermediate-audio retention with scoped inspection and confirmed
  cleanup
status: accepted
audience: null
scopes: []
source_refs:
  - tl:task-0066
paths:
  - ttsforge/cli/app.py
  - docs/audio-retention.md
issues: []
prs: []
sources: []
contributors: []
breaking: false
internal: false
order: 2
---

Interactive conversions persist confirmed preferences; storage inspection is read-only
and manual cleanup previews and confirms eligible candidates.
