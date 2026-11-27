# Inference API

NoteTaker exposes its existing metadata worker as an asynchronous service. Capture produces a durable page before model execution. Clients can discover the configured model, request metadata for a saved page, poll a persistent job, and inspect the model identity, output, timings, or failure. Existing capture, search, manual correction, recrop, and retry routes use the same queue.

## Try a complete workflow

```bash
uv sync --locked
mkdir -p data
set -o pipefail
uv run scripts/api_demo.py 2>&1 | rg '\[notetaker\]' > data/api-demo-debug.log
```

This starts an isolated local service, generates a replay image, captures a page, submits inference, replays the same request ID, polls completion, saves a manual correction, regenerates metadata, and verifies the correction remains searchable. It uses an ephemeral password in process memory. The report and full service log are written to `data/api-demo/`. Metadata is explicitly synthetic. The demonstration measures service behavior on the development machine.

To use a persistent development service, set `provider = "fake"` in your TOML configuration and follow the normal setup and serve commands in the README. Use `provider = "hailo"` and an appropriate model file for the hardware smoke test.

## Model catalog

Authenticated `GET /api/models` returns the one configured backend with a stable model ID. Choosing another model requires updating configuration and restarting the service.

```json
[
  {
    "id": "fake/note-metadata@unversioned",
    "model_id": "note-metadata",
    "model_revision": "unversioned",
    "provider": "fake",
    "enabled": true,
    "synthetic": true,
    "strategy": "full",
    "input_size": 336,
    "config_fingerprint": "...",
    "model_sha256": null,
    "model_file_error": null
  }
]
```

Set optional `model_id` and `model_revision` in TOML to identify a deployed model. Existing configurations use `note-metadata` and `unversioned`. The compiled Hailo artifact is hashed when describing the model. The catalog describes configuration at service startup; successful worker results include the descriptor captured when the provider loads. Keep compiled model files immutable for a running service and restart when replacing one.

## Submit and poll

All routes require the same HTTP Basic credentials as the UI. Use the local address from your configuration. `curl --user notetaker` prompts for the password so it stays out of shell history.

First capture a page with `POST /api/capture` and retain its `id`, or choose an existing page from `GET /api/pages`. Then submit the model ID returned by the catalog and a UUID you generate once for the request.

```bash
curl --user notetaker -i http://127.0.0.1:8000/api/pages/PAGE_ID/inference \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"24b1c89a-452b-4a48-9412-98c8b0d83093","model_id":"fake/note-metadata@unversioned"}'
```

The response is HTTP 202 with `Location: /api/jobs/JOB_ID` and the job representation. Poll that route to read status, timestamps, attempts, page generation, errors, output metadata, and metrics. `model` records the execution descriptor when a worker claims the job and is refreshed from the successful worker result. It is null for work that has never started. `metadata` and `metrics` are populated after successful completion.

```bash
curl --user notetaker http://127.0.0.1:8000/api/jobs/JOB_ID
curl --user notetaker http://127.0.0.1:8000/api/openapi.json
```

The protected OpenAPI document contains request and response schemas. Existing jobs in older databases are migrated when the repository opens. Historical model identity that was never recorded remains unknown.

## Retry and failure behavior

- Repeating a request UUID for the same page and model returns its original job, including after later requests or recrops. Reusing the UUID with a different page or model returns HTTP 409.
- A new request attaches to a current queued or running job. A new request after completion or failure starts another run. The legacy `/retry` route retains its page response.
- Recropping supersedes the old generation. Run and claim identities fence completion so an old crop, earlier run, or interrupted attempt cannot overwrite the current result.
- Interrupted running work is recovered with bounded attempts. The inference supervisor pauses after three consecutive failures. A retry or valid submission resumes it.
- The model process has a hard deadline. A failed inference preserves the saved page and its reviewed metadata. A subsequent run may execute again after an interruption, while only the current claim can commit its result.
- Queue history persists in SQLite across service restarts. Use one service instance and one Uvicorn worker per data directory.

Inspect the structured `[notetaker]` log for run IDs, generation, attempts, and model details.

## Laptop image import

`POST /api/import` accepts multipart fields `image` (one JPEG/PNG/HEIC file),
`course` (1–100 characters), `event_id` (UUID), and `force` (`true` or `false`).
The authenticated response is HTTP 201 with the saved page, including separate
`inference_status`. Saving does not wait for AI. Repeating the same UUID and source
bytes returns the existing page; different bytes return 409. Quality/decode failures
return 422, oversized uploads return 413, and a busy processor returns 409.
A 504 means completion is uncertain: retry the same UUID, rather than making a new
capture. Invalid/multiple file parts are rejected by the multipart parser.

`POST /api/camera/start` and `/api/camera/stop` control the configured source.
Start acknowledges the control request; poll `/api/status` for actual readiness,
resolution, and camera permission/device errors. Upload-only and webcam profiles
both start without opening a camera; explicit start selects `webcam_index`.

`GET /api/pages/{id}/image/thumbnail` serves a JPEG thumbnail (older pages fall back
to their corrected image). `/image/source` downloads the unchanged uploaded bytes
as `source.bin`; it returns 404 for pages without an uploaded source file. The
normalized original PNG and corrected PNG remain available through existing routes.

`GET /api/status` includes sampled application/model memory, available system RAM,
and swap telemetry when supported. GPU/unified memory is not double-counted as a
separate allocation. See the laptop setup guide for measurement limitations.
