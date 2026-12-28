# Local API server

The HTTP API is distributed as the optional `ttsforge-server` addon. It is the interface used by TTSForge Studio and other clients, not a browser application. Core-only TTSForge installations do not start an HTTP server.

## Install and start

Install the addon in the same Python environment as TTSForge:

```bash
python -m pip install ttsforge-server
```

Set a private bearer token, then start the foreground server:

```bash
export TTSFORGE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
ttsforge-server start --port 8765 --state-dir ~/.local/state/ttsforge
```

The TTSForge host command is `ttsforge server start`. The standalone module command is `python -m ttsforge_server start`. During the transition, `ttsforge serve` and `python -m ttsforge.server` remain compatible wrappers when the addon is installed.

The server binds to `127.0.0.1` by default. It accepts loopback addresses such as `127.0.0.1`, `::1`, and `localhost`, and rejects non-loopback hosts. The default port is `8765`; `--port 0` asks the operating system to choose a port. A token is required through `--token` or `TTSFORGE_TOKEN`.

After Uvicorn starts, the process writes one JSON readiness record to stdout. It contains `type` (`server.ready`), `host`, the actual `port`, and `api_version`. Uvicorn diagnostics go to stderr. Startup failures exit nonzero without a readiness record.

If HTTP dependencies are missing, the launcher prints:

```text
The TTSForge server addon requires its HTTP dependencies.
Install with: uv pip install "ttsforge-server"
```

The server logs an unexpected-error traceback only when `--debug` is enabled. The client receives the same generic error response in either mode.

## Local security boundary

All `/api/v1` endpoints except `/api/v1/health` require `Authorization: Bearer <token>`.
The token is compared in constant time and is not written to normal logs.

The API accepts same-origin requests, the built-in Tauri origins `tauri://localhost`,
`https://tauri.localhost`, and `http://tauri.localhost`, and any additional origins
explicitly passed with `--allow-origin`. Repeat that option for multiple origins.
Wildcard origins are rejected, and credentialed CORS is disabled.

The API can inspect and import local files, so keep it on loopback and treat its bearer
token as a local capability. Do not expose it through a network interface or proxy it to
an untrusted browser.

The v1 OpenAPI 3.1 schema is checked in at
[`docs/api/openapi-v1.json`](api/openapi-v1.json). Swagger UI and ReDoc are disabled,
but `GET /openapi.json` publicly serves the runtime schema as contract metadata.
Protected API operations declare HTTP bearer authentication in both schemas.

## Status and doctor

`ttsforge server status` checks `/api/v1/health` once with a bounded timeout and response-size limit. It does not send a bearer token. Use `--endpoint` for a base URL or `--host` and `--port` for the default loopback endpoint. Exit codes are 0 for healthy, 1 for unreachable, unhealthy, or incompatible responses, and 2 for invalid configuration.

`ttsforge server doctor` checks package versions and addon compatibility, required imports, the worker module, and state-directory accessibility. It does not create state, start workers, or read or print bearer-token values. A missing state directory is a warning. Required-check failures return exit code 1. `--json` produces machine-readable output.

## Managed G2Lex assets

All pronunciation routes require the bearer token. Upload a local dictionary with
`POST /api/v1/catalog/g2lex-files?engine=ENGINE` as multipart field `file`; the default
streamed size limit is 16 MiB. The server validates the bytes through Readio and stores
a write-once copy under its state directory. The response exposes an opaque asset ID,
sanitized filename, and SHA-256 digest, never the server path. Inspect an uploaded asset
with `GET /api/v1/catalog/g2lex-files/{asset_id}/inspect?engine=ENGINE`.

Profiles and jobs refer to managed assets by asset ID and expected digest. Arbitrary
client-supplied server paths are rejected. Assets are token-owned and remain in the
server state directory; TTSForge does not currently provide an asset-delete endpoint or
automatic asset garbage collection. Keep the state directory and its backup while saved
profiles or persisted jobs can reference an asset. Do not remove uploaded bytes as part
of rollback or while jobs are queued or active.

Named lexicons are discovered and inspected through `/api/v1/catalog/lexicons` and
`/api/v1/catalog/lexicons/inspect`. The effective stack endpoint is scoped to a saved
narration at `/api/v1/projects/narrations/{narration_id}/pronunciation-stack`; TTSForge
delegates precedence and fallback reporting to Readio.

## State and worker lifecycle

The default state directory is `~/.local/state/ttsforge`. Uploaded sources are stored
under `imports/<source_id>/<sanitized-filename>` with server-managed ownership metadata.
Uploads are limited to 2 GiB. Startup cleanup removes only unclaimed imports older than
the 30-day default retention period. Preflight and job submission claim imported
sources; claimed sources are not removed by startup cleanup and can be explicitly
deleted through the API.

Imports, managed projects, and outputs use separate directories. An imported source gets
`projects/<source_id>` and `outputs/<source_id>/<source-basename>.m4b` as default
project and output paths. Explicit client paths are preserved. A direct local source
path is not copied or owned by the server.

Conversion jobs run in isolated Python child processes, with one worker active at a time
by default. Job records and bounded event history are persisted in SQLite at
`<state-dir>/jobs.sqlite3`. Queued jobs resume in FIFO order after restart. Jobs
interrupted in `preparing` or `running` become failed with code
`job_interrupted_by_restart`; use the retry endpoint to create a new job that runs
normal preflight again. Cancelling a job terminates its worker process tree, and server
shutdown also stops active workers.

Terminal job records are capped at 100, with the oldest terminal records pruned first.
Queued and active jobs are never pruned. `GET /api/v1/jobs` supports state, limit, and
an exclusive `before` job-ID cursor. Event pages report `first`, `next`, and `truncated`
so Studio can detect when bounded event history has dropped older events.

See the [Studio API reference](studio-api.md) for endpoints and request formats.
