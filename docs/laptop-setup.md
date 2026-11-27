# Laptop development and Pi migration

NoteTaker uploads photos or captures webcam frames, saves the original and corrected
page, and optionally proposes titles/tags with a local VLM. It does not transcribe
handwriting or equations. All AI output is unreviewed and editable.

## Start without a model

From the repository root on an Apple Silicon Mac:

```bash
uv sync --locked
uv run notetaker --config deploy/laptop.toml setup
uv run notetaker --config deploy/laptop.toml serve
```

Open http://127.0.0.1:8000 and sign in as `notetaker` with your setup password.
Upload JPEG, PNG, or HEIC images and select a course. If page detection or quality
checks reject a photo, use **Save full image anyway**, then adjust its corners.
Use **Start camera** to request webcam access; grant permission to the terminal
application in macOS settings if needed. Stop the camera when finished. Change
`webcam_index` in the profile to select another device. Automatic capture is opt-in.
The displayed resolution is the actual webcam frame size, not a quality promise.
Uploads and search continue to work without camera access.

The source file is preserved byte-for-byte. A separate original PNG has orientation
normalized for cropping. Source downloads use `/api/pages/{id}/image/source`.
The upload limit is 25 MiB / 24 megapixels. Export larger phone photos at a lower
resolution. Images are processed one at a time; busy requests can be retried.

## Enable local metadata

Install the macOS version of [Ollama](https://ollama.com/download/mac). Download the
model explicitly with your ordinary Ollama installation:

```bash
ollama pull qwen2.5vl:3b
```

The quantized model download is about 3.2 GB; runtime memory is larger. Edit the
laptop profile with `vim deploy/laptop.toml` and set `provider = "ollama"`.
Restart NoteTaker. Use **Retry metadata** for previously saved pages.

NoteTaker starts its own Ollama server on **127.0.0.1:11435** using the same user's
model directory. It never attaches to or terminates your service on port 11434.
An occupied port is an error. Models are not downloaded during capture. One model
and one request run at a time, using 4096 context tokens and at most 180 output
tokens. Input images preserve aspect ratio and have a longest edge of 1024 pixels.
The model unloads after two idle minutes. The entire job has a 60-second deadline;
a timeout recycles the dedicated server and its model workers. Three consecutive
failures pause inference; a retry resumes it. Below 3 GiB available host memory,
new jobs wait while capture and manual metadata remain available.

```bash
uv run notetaker --config deploy/laptop.toml smoke --image evaluation/replay/demo.png --output data/laptop-model-smoke.json
```

Use a real page path instead for handwriting feasibility. This command requires
`provider = "ollama"`. A successful smoke test proves execution, not accuracy.
The model digest and runtime version appear in per-job metrics. Pin the tested
Ollama release/model digest in your experiment records; model tags can change.

## Measurements and limits

Planning budgets: non-model processes below 1 GiB peak, model working allocation
roughly 4–6 GiB, combined target below 8 GiB on a 16 GiB machine. These are targets,
not enforced memory ceilings or measured performance claims. macOS GPU memory
shares physical RAM. RSS sums may double-count shared pages and do not fully
measure GPU allocations; unavailable accelerator memory is reported as null.

```bash
uv run notetaker --config deploy/laptop.toml serve 2>&1 \
  | rg '\[notetaker\]' > notetaker-laptop-debug.log
```

The resource sampler records application/model RSS separately, CPU time, available
RAM, swap use where permitted, and sampled peaks. Records do not contain note text.
Measure both cold starts and warm jobs. Inspect swap growth and memory pressure
in Activity Monitor as well as the report.

Run 50 sequential imports of one supplied photo without changing your normal
library. Use a fresh output directory for each run:

```bash
uv run scripts/laptop_soak.py --image evaluation/replay/demo.png --count 50 --output data/laptop-soak 2>&1 \
  | rg '\[notetaker\]' > notetaker-soak-debug.log
```

Add `--webcam-seconds 1800` for the 30-minute live-camera check. It requests camera
access and records readiness/errors and memory each second. The report explicitly
labels repeated pages and disabled inference. Run the regular application with
Ollama separately to measure combined inference/capture pressure.

Start handwriting evaluation with **20 development pages and 10 held-out pages**,
split by lecture session and physical page. Write held-out queries before looking
at AI suggestions. Use the existing manifest and review formats in
[evaluation/README.md](../evaluation/README.md). Run full-page and sequential crop
strategies on development data, freeze the choice, then evaluate held-out pages.
Keep manual, raw-AI, and corrected-AI retrieval indexes identical except metadata.
Report Recall@5, reciprocal rank, correction rates, p50/p95 timings, and failures.
Raw benchmark artifacts contain metadata for evaluation; structured logs do not.
No real-coursework measurements are supplied with synthetic tests.

## Raspberry Pi migration

Use `deploy/pi.toml` with Picamera2 and a supported Hailo-compiled VLM. The Ollama
model cannot run directly on Hailo. Images, database, interface, metadata validation,
and search remain shared. Re-test camera quality, input resolution, inference,
thermals, memory, and systemd startup on the Pi. Keep laptop/Pi reports separate.

Stop NoteTaker before transferring its complete data directory, including any
SQLite WAL/SHM files. Configure the destination data path and protect its setup
password file. Model downloads stay outside the data directory. Back up the data
before starting a newer version; added source/thumbnail columns preserve older
pages, whose thumbnail endpoint falls back to their corrected image.
