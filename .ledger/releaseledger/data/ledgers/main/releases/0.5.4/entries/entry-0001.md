---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: 0.5.4
kind: added
summary: Added an option for speech synthesis API clients to select the spaCy model tier
status: accepted
audience: null
scopes: []
source_refs:
  - git:5869275c95aa98ac0ed9277f2218598b112b36fd
paths:
  - docs/api/openapi-v1.json
  - tests/test_server_models.py
  - tests/test_server_speech.py
  - ttsforge/server/models.py
  - ttsforge/server/requests.py
issues: []
prs: []
sources:
  - git:5869275c95aa98ac0ed9277f2218598b112b36fd
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---
