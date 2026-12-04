---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0003
release_version: 0.5.3
kind: added
summary:
  Added desktop API support for document rendering jobs, voice and speech profiles,
  speech inventory, and WAV synthesis
status: accepted
audience: null
scopes: []
source_refs:
  - git:e34d59cee1782190755035391cdde5caeaab0a23
paths:
  - docs/api/openapi-v1.json
  - pyproject.toml
  - tests/fixtures/desktop_acceptance.speech.toml
  - tests/fixtures/desktop_acceptance.ssmd.md
  - tests/test_dependency_contract.py
  - tests/test_packaging.py
  - tests/test_server_api.py
  - tests/test_server_contract.py
  - tests/test_server_desktop_acceptance.py
  - tests/test_server_document_jobs.py
  - tests/test_server_documents.py
  - tests/test_server_job_api.py
  - tests/test_server_job_store.py
  - tests/test_server_jobs.py
  - tests/test_server_profiles.py
  - tests/test_server_speech.py
  - tests/test_server_worker.py
  - ttsforge/application/errors.py
  - ttsforge/readio_backend.py
  - ttsforge/server/app.py
  - ttsforge/server/job_store.py
  - ttsforge/server/jobs.py
  - ttsforge/server/models.py
  - ttsforge/server/requests.py
  - ttsforge/server/routers/__init__.py
  - ttsforge/server/routers/catalogs.py
  - ttsforge/server/routers/documents.py
  - ttsforge/server/routers/profiles.py
  - ttsforge/server/routers/speech.py
  - ttsforge/server/routers/system.py
  - ttsforge/server/worker.py
issues: []
prs: []
sources:
  - git:e34d59cee1782190755035391cdde5caeaab0a23
contributors:
  - "@holgern"
breaking: false
internal: false
order: 3
---
