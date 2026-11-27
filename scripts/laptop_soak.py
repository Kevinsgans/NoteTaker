"""Measure sequential imports and optional live webcam stability without AI claims."""

import argparse
import json
import logging
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path

from notetaker.config import load_config
from notetaker.runtime import Runtime
from notetaker.telemetry import event, provenance


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="deploy/laptop.toml")
    parser.add_argument("--image", required=True)
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--webcam-seconds", type=int, default=0)
    parser.add_argument("--output", default="data/laptop-soak")
    args = parser.parse_args()
    if args.count < 1 or args.webcam_seconds < 0:
        parser.error("count must be positive and webcam duration nonnegative")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "report.json"
    if report_path.exists():
        parser.error("Use a fresh output directory")
    config = replace(
        load_config(args.config),
        data_dir=str(output / "notes"),
        camera="upload",
        auto_capture=False,
        provider="disabled",
    )
    runtime = Runtime(config)
    records, camera_states = [], []
    runtime.start()
    try:
        with (output / "raw.jsonl").open("x") as raw:
            for index in range(args.count):
                # Worker deletes the staging file, never the supplied source image.
                with tempfile.NamedTemporaryFile(dir=output, delete=False) as temp:
                    source = Path(temp.name)
                    with open(args.image, "rb") as src:
                        import shutil

                        shutil.copyfileobj(src, temp, 1024 * 1024)
                start = time.monotonic()
                try:
                    result = runtime.command(
                        "import",
                        timeout=60,
                        path=str(source),
                        course="Soak test",
                        force=True,
                        request_id=str(uuid.uuid4()),
                    )
                finally:
                    source.unlink(missing_ok=True)
                record = {
                    "index": index,
                    "save_ms": (time.monotonic() - start) * 1000,
                    "page_id": result["page_id"],
                    "resources": runtime.status.get("resources"),
                }
                records.append(record)
                raw.write(json.dumps(record) + "\n")
                raw.flush()
                event("soak_import", **record)
            if args.webcam_seconds:
                runtime.command("start")
                deadline = time.monotonic() + args.webcam_seconds
                while time.monotonic() < deadline:
                    record = {
                        "camera": runtime.status["camera"],
                        "resources": runtime.status.get("resources"),
                    }
                    camera_states.append(record["camera"])
                    raw.write(json.dumps(record) + "\n")
                    raw.flush()
                    event("soak_camera", **record)
                    time.sleep(1)
                runtime.command("stop")
        summary = {
            "provenance": provenance(config),
            "imports": len(records),
            "distinct_pages": 1,
            "quality_claim": False,
            "inference_tested": False,
            "webcam_seconds": args.webcam_seconds,
            "webcam_ready_samples": camera_states.count("ready"),
            "webcam_error_samples": sum(s not in {"ready", "stopped"} for s in camera_states),
            "resources": runtime.status.get("resources"),
            "note": "Repeated imports measure resource behavior, not accuracy on distinct coursework",
        }
        report_path.write_text(json.dumps(summary, indent=2))
        event("soak_complete", imports=len(records), output=str(report_path))
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
