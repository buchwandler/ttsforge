---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: 0.5.5
kind: changed
summary: Improved live conversion progress reporting and renderer failure diagnostics
status: accepted
audience: null
scopes: []
source_refs:
  - git:fe64c7909bfde86925fc91054d79053cbb7147d1
paths:
  - tests/test_application_events.py
  - tests/test_cli_app.py
  - tests/test_readio_backend.py
  - tests/test_readio_progress.py
  - ttsforge/application/events.py
  - ttsforge/cli/app.py
  - ttsforge/cli/progress.py
issues: []
prs: []
sources:
  - git:fe64c7909bfde86925fc91054d79053cbb7147d1
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---
