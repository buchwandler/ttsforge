---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: 0.5.3
kind: changed
summary: Changed resource operation responses to exclude the cancelled state
status: accepted
audience: null
scopes: []
source_refs:
  - git:e7635e74b4a1bb57e4a52e97521c7084dda02dc3
paths:
  - docs/api/openapi-v1.json
  - docs/studio-api.md
  - tests/test_server_resource_operations.py
  - ttsforge/server/models.py
  - ttsforge/server/resource_operations.py
issues: []
prs: []
sources:
  - git:e7635e74b4a1bb57e4a52e97521c7084dda02dc3
contributors:
  - "@holgern"
breaking: true
internal: false
order: 2
---
