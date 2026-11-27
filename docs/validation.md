# Current scanner-only validation

Removed the unrelated game, pose bridge, game documentation, CLI entry point, optional dependency, and four game tests. The scanner, metadata inference API, recovery/storage, search, Pi/Hailo adapters, and evaluation tools remain.

The current suite passes **51 tests** on the development Mac. Ruff lint and formatting checks pass, and the source distribution and wheel build successfully. The rebuilt wheel contains no game modules. The existing Starlette test-client deprecation warning remains non-blocking.

These are local software checks; physical Pi/Hailo performance and handwriting accuracy remain unverified. Earlier test counts below are historical and should not be treated as the current scanner-only test count.

# Inference service validation on November 18 2026

The development Mac ran Python 3.14.6. The historical combined suite passed **55 tests**, including four tests for an unrelated experiment that has since been removed. See the current scanner-only results above. Ruff lint and format checks passed, and the source distribution and wheel built successfully. The test-client deprecation warning recorded below is still present.

New regression coverage includes migration from the earlier job schema, persistent request replay and conflicts, concurrent submissions, model selection after reconfiguration, stale crop/run/attempt completion, actual model identity, authenticated schemas, and first-capture timing that excludes subsequent runs.

The real local HTTP service passed `uv run scripts/api_demo.py`. It used a generated image and the synthetic metadata backend. Capture, HTTP 202 submission, polling, request replay, manual correction, metadata regeneration, and search completed successfully. Report fields `request_replayed`, `manual_title_preserved`, and `authenticated_openapi` were all true. Artifacts are under ignored `data/api-demo/`.

These results establish the local service workflow and recovery contracts. Hardware inference quality and Pi performance still require the measurements listed below. The new endpoint contracts and demo are documented in [Inference API](inference-api.md).

## Earlier scanner validation on October 6 2026

These results were obtained on the development Mac (ARM64, Python 3.14.6). Camera input was a generated printed-text image, not handwriting. Hailo inference was mocked/faked for integration tests. These observations do not establish Raspberry Pi performance, real handwriting accuracy, or achievement of the portfolio targets.

## Automated checks

- **32 tests passed** in the final complete suite.
- Ruff lint and format checks passed.
- Python source distribution and wheel built successfully, including browser assets.
- One dependency warning: Starlette deprecates its HTTPX-based test client. It did not affect test results.

Coverage includes page detection/warping and blur rejection; stability/rearming; automatic capture without repeated saves; preserved original images; idempotent capture events and perceptual duplicate flags; inference failures and hard timeout termination; absent model with functioning capture; malformed VLM output and context cleanup; manual edits surviving late model output; stale jobs invalidated by recropping; session leakage checks; frozen-output human review and retrieval comparisons; authenticated API access and cross-origin write rejection.

Durability tests terminate a subprocess after writing the original, writing the corrected image, flushing the manifest, renaming the directory, starting the database transaction, and committing. Recovery retains complete saves and withholds incomplete ones. Disk-full and corrupt-orphan conditions are also tested. This is process-crash testing, not a physical power-loss test.

## Browser verification

Headless installed Chrome exercised capture → saved page → fake metadata → manual edit → search → corner adjustment. The test passed at 1440-pixel desktop width and 390-pixel mobile width with no JavaScript errors and no horizontal page overflow. Screenshots were visually inspected.

Run again with your Chrome/Chromium executable:

```bash
uv run --with playwright scripts/browser_smoke.py --browser '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
```

The script uses an isolated temporary data directory and an ephemeral password kept in process memory. It does not change your application password or notes. Artifacts are written under `data/browser-smoke/`: desktop/mobile screenshots and server log. The test environment is removed afterward.

## Measured synthetic observations

| Observation | Result | Sample and scope |
| --- | --- | --- |
| Page crop IoU | 0.9983 | One generated flat rectangular page |
| Mean corner error | 0.49 pixels | Same synthetic page, annotated known rectangle |
| CPU preprocessing | 4.65 ms | Single recorded-image benchmark |
| Replay processing total | 13.14 ms | Includes output PNG write; excludes camera/AI |
| Capture-to-durable-save | 19.74 ms | One browser-triggered replay capture |
| Capture-to-searchable | 253.68 ms | Same replay capture, **fake** metadata, cold worker |

These are individual observations, not statistically useful latency distributions. The benchmark supports p50/p95 reporting for larger datasets, with sample counts and nulls for missing measurements. Model retries/recrops are excluded from first-capture end-to-end metrics. Cold and warm inference are reported separately by the log summarizer.

Local raw artifacts: `data/demo-benchmark/report.json`, `data/demo-benchmark/raw.jsonl`, `data/browser-smoke/server.log`, and `data/browser-smoke/metrics.json`. They are ignored by Git; archive relevant artifacts alongside the final coursework report. The synthetic benchmark's zero retrieval score with inference disabled is expected and is not a model-quality result.

## Remaining hardware/data validation

- Camera Module 3 focus, exposure, sensor-mode transitions, camera disconnect/reconnect, and actual screen interaction.
- Hailo-10H driver/firmware/runtime/model compatibility and real VLM output quality. Pin the successful combination via the hardware smoke report.
- Development calibration and full-page-versus-tiles selection on actual handwriting.
- Frozen 30-page/30-query held-out evaluation, correction measurements, and retrieval improvement.
- Sustained Pi temperatures, throttling, host memory, startup/restart, disk-full operation, and physical power-loss recovery.

CI configuration covers Linux/Python 3.11 and 3.13; remote CI has not been run from this workspace.

## Laptop implementation verification

Implemented upload-only startup, JPEG/PNG/HEIC import with orientation normalization,
source preservation, thumbnails, explicit webcam controls, bounded image work,
and a dedicated local Ollama backend. Existing Pi/Hailo adapters remain available.

- Python regression tests cover upload limits, real worker integration, HEIC,
  idempotency/conflicts, recovery of supplemental files, stale inference after
  recrop, mocked camera denial/disconnect, low-memory queuing, model failures,
  dedicated-server ownership/timeout cleanup, and disk-full save failures.
- Ruff lint/format checks and wheel/source builds pass.
- Headless browser checks pass: capture, fake inference, metadata edits, search,
  recrop, photo upload, camera stop, desktop/mobile widths, no JavaScript errors.
  Screenshots are generated under `data/laptop-browser-final/`.
- 50 sequential synthetic imports completed. A real installed Ollama model also
  completed cold/warm synthetic-image inference. See the committed
  [raw measurements and limitations](../evaluation/results/laptop-implementation/README.md).

No real handwriting retrieval result, 30-minute webcam endurance result, or Pi
performance claim is made. Those checks require the user's dataset/hardware.

## Interface redesign

The library now sits beside a compact add-page panel with separate photo/camera
controls. Page review uses a keyboard-accessible modal with a constrained document
preview and separate metadata pane. AI-off, queued, unreadable, and failed states
have actionable text; generation is hidden when the configured provider is disabled.
Unsaved edits are protected on dismissal and recrop. Unchanged library polling no
longer rebuilds cards and steals focus. No external fonts or frontend framework
were added.

Design guidance: Anthropic's public
[frontend-design skill](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md),
reviewed through the skills.sh directory. Applied a cool paper/blue palette,
restrained typography, progressive disclosure, and explicit empty/error states.
No third-party skill code was executed or installed globally.

Validation: 76 Python tests pass; JavaScript syntax and diff checks pass. Browser
smoke covers upload, capture, metadata, search, recrop, desktop/mobile layout,
Escape dismissal, unsaved-edit confirmation, and disabled-model messaging.
Screenshots: `data/design-revamp-final/` (desktop, review, mobile, AI disabled).
