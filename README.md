# NoteTaker

NoteTaker captures handwritten notes, preserves the source images, and turns model suggestions into editable, searchable metadata. It combines an authenticated FastAPI service, a durable SQLite job queue, isolated camera and inference workers, and a measured evaluation workflow.

## Project scope

For close-up photos with corners outside the frame, see [how estimated crops work](docs/clipped-pages.md).
For sideways or upside-down scans, see [rotating a saved page](docs/page-rotation.md).

The resume project consists of:

- Camera capture, page detection, perspective correction, and blur/exposure checks.
- Original-image preservation, durable storage, background inference, and crash recovery.
- Editable titles/tags, metadata search, and an authenticated browser/API interface.
- Raspberry Pi camera and Hailo VLM adapters, plus reproducible evaluation tools.

Hardware adapters are implemented, but Pi/Hailo operation and handwriting quality still require physical-device validation. Local tests use recorded images and synthetic or mocked inference; an additional laptop smoke test uses a real Ollama model on a synthetic page. The project does not include general object detection, pose tracking, or games. Raspberry Pi's detection demos are separate hardware experiments, not NoteTaker features.

## Inference service

API clients can discover the configured model, submit metadata work with an idempotency UUID, poll persistent job history, and inspect model provenance and stage timings. Capture and manual correction keep working when inference fails. Completed metadata is validated before it enters the search index.

```bash
uv sync --locked
mkdir -p data
set -o pipefail
uv run scripts/api_demo.py 2>&1 | rg '\[notetaker\]' > data/api-demo-debug.log
```

The isolated demo runs capture, asynchronous inference, request replay, human correction, regeneration, and search against the real local service. It writes a synthetic-provider report to `data/api-demo/report.json`. See the [API contract and examples](docs/inference-api.md).

| Interface | Purpose |
| --- | --- |
| `GET /api/models` | Discover the configured backend and model identity |
| `POST /api/pages/{id}/inference` | Submit metadata work and receive HTTP 202 plus a job URL |
| `GET /api/jobs/{id}` | Poll persisted status, output, errors, attempts, and timings |
| `GET /api/openapi.json` | Read authenticated request and response schemas |
| Capture, search, corrections, and recrop | Use the original browser workflow or its REST endpoints |

## Embedded scanner

A local note scanner for Raspberry Pi 5, Camera Module 3, and AI HAT+ 2. Capture and search work without inference. The original color image is preserved; suggested titles and tags can be corrected.

**Status:** implemented and tested with recorded/synthetic images on a development machine. Pi camera integration and Hailo inference require the hardware smoke test. No coursework accuracy or Pi latency result is claimed.

## Run on a laptop

```bash
uv sync --locked
uv run notetaker --config deploy/laptop.toml setup
uv run notetaker --config deploy/laptop.toml serve
```

Open <http://127.0.0.1:8000>. Username: `notetaker`; password: the one chosen during
setup. Upload JPEG, PNG, or HEIC photos, or explicitly start the webcam. The laptop
profile starts without AI so capture, correction, and search work immediately.

See [laptop setup and memory budgets](docs/laptop-setup.md) for enabling Ollama,
model downloads, resource measurements, webcam permission, and migration to Pi.
The local VLM proposes titles and tags, not complete handwriting transcription.

For recorded-image development, run `uv run notetaker demo`, set `camera = "replay"`
in your configuration, and use **Next replay frame**. Set `provider = "fake"` only
for explicitly synthetic pipeline testing. The default configuration now uses
upload-only mode; it does not require a camera or replay folder.

The interface includes automatic/manual capture, course labels, original/corrected
images, four-corner correction, editable metadata, filtered search, inference retry,
and stage timings. Auto capture is opt-in. **Save full image anyway** bypasses
quality rejection so an uploaded photo can be cropped manually.

```bash
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
```

## Architecture

- `capture`: shared bounded import/decode, quality checks, and durable saving.
- `camera`: the sole camera owner runs webcam, Picamera2, or recorded-image capture in a process. A bounded shared buffer holds only the latest preview.
- `vision`: CPU OpenCV page detection, quality scoring, stability/rearm logic, and perspective correction.
- `storage`: image directories and SQLite WAL/FULL transactions. Complete staging manifests can be recovered after interruption. Inference jobs are persisted alongside pages.
- `inference`: one persistent Hailo or local Ollama client worker, supervised with a hard per-job deadline; a fake provider supports offline tests.
- `runtime` and `app`: worker coordination, authenticated FastAPI endpoints, and a responsive local interface.
- `evaluation`: fixed-split replay measurements, retrieval ablations, human review scoring, and structured-log summaries.

See [architecture and durability](docs/architecture.md), [Pi deployment](docs/pi-setup.md), and [evaluation protocol](evaluation/README.md).

## Debug a complete capture flow

Run the service, capture a page in the browser, then stop with Ctrl-C:

```bash
uv run notetaker serve 2>&1 | rg '\[notetaker\]' > notetaker-debug.log
uv run notetaker summarize-log --log notetaker-debug.log --output data/live-metrics.json
```

Every measurement has a `[notetaker]` prefix. Model output and images stay local. A Pi startup records package versions, model/configuration hashes, RAM, firmware identification where available, and throttling state in `data_dir/provenance.json`. Save this file alongside logs for each run.

For a deterministic recorded-image flow:

```bash
uv run notetaker benchmark --manifest evaluation/demo.jsonl --queries evaluation/demo-queries.jsonl --output data/demo-benchmark 2>&1 | rg '\[notetaker\]' > notetaker-benchmark.log
```

The demo manifest is explicitly synthetic. Replace it with actual held-out notes before making quality claims. Reports use `null` for unavailable/unmeasured fields.

Development test results, screenshots, synthetic observations, and remaining hardware checks are recorded in [validation.md](docs/validation.md).
