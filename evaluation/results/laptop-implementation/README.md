# Laptop implementation evidence

Recorded during implementation on an Apple Silicon Mac with **24 GiB host RAM**.
These are synthetic integration measurements, not coursework or Pi results.

- `import-raw.jsonl`: 50 sequential imports of the generated 1280×960 demo image.
- `import-report.json`: configuration fingerprint, host provenance, and sampled memory.
- `model-cold-warm.json`: two consecutive real Ollama requests on the same synthetic
  image, using the already-installed `qwen3-vl:4b-instruct` model. The default
  documented `qwen2.5vl:3b` was not downloaded/tested. Full model digest, runtime
  version, input size, output, and timings are in the artifact.

Observed import call latency (including worker dispatch): p50 **228.6 ms**, p95
**231.6 ms**. Sampled application RSS peaked at **213.2 MiB** with inference disabled.
The image is small and synthetic; these results do not establish memory/latency
bounds for 24-megapixel photos or sustained model inference.

Final model request times: **4.23 s cold**, **0.84 s warm**. These include local HTTP
and model execution; application/server startup is outside this particular stage
metric. The output contained a valid title and five tags. Two requests cannot
establish a latency distribution or retrieval quality. Model RSS is recorded
separately from Python worker RSS; unavailable GPU memory is null. Existing swap
usage is not evidence that NoteTaker caused swapping.

Reproduce imports using `scripts/laptop_soak.py` and the commands in
`docs/laptop-setup.md`. Generate the fixture with `uv run notetaker demo`.
For model checks select the same installed model and use the `smoke` command;
consecutive requests through the running application retain the model for warm
measurements. Keep each new run in a separate output directory.

Still required: large-photo resource testing, a 30-minute live webcam run, the
20-development/10-held-out coursework evaluation, and physical Pi/Hailo checks.
