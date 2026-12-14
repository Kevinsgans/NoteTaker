"""Bounded image decoding and shared durable capture operations."""

import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from .storage import RequestConflict
from .telemetry import sha256_file
from .vision import OpenCVProcessor

register_heif_opener()


class CaptureService:
    def __init__(self, config, repo):
        self.config, self.repo = config, repo
        self.processor = OpenCVProcessor(config)

    def save(
        self,
        image,
        course,
        event_id=None,
        force=False,
        source=None,
        metrics=None,
        *,
        allow_clipped=True,
    ):
        if image.shape[0] * image.shape[1] > self.config.image_max_pixels:
            raise ValueError("Image exceeds the pixel limit")
        result = self.processor.process(image, force=force, allow_clipped=allow_clipped)
        return self.repo.save(
            image,
            result["corrected"],
            course,
            {
                **(metrics or {}),
                "preprocess_ms": result["preprocess_ms"],
                "quality": result["quality"],
            },
            corners=result["corners"],
            event_id=event_id,
            source=source,
        )

    def import_file(self, path, course, event_id, force=False):
        start = time.monotonic()
        path = Path(path)
        if path.stat().st_size > self.config.upload_max_bytes:
            raise ValueError("Upload exceeds the byte limit")
        digest = sha256_file(path)
        with self.repo.connection() as db:
            row = db.execute(
                "SELECT id,source_sha256 FROM pages WHERE event_id=?", (event_id,)
            ).fetchone()
        if row:
            if row["source_sha256"] != digest:
                raise RequestConflict("event_id was already used for different content")
            return self.repo.get(row["id"])
        try:
            with Image.open(path) as source:
                if source.format not in {"JPEG", "PNG", "HEIF", "HEIC"}:
                    raise ValueError("Use a JPEG, PNG, or HEIC image")
                if source.width * source.height > self.config.image_max_pixels:
                    raise ValueError("Image exceeds the pixel limit; export a smaller photo")
                rgb = ImageOps.exif_transpose(source).convert("RGB")
                image = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
                del rgb
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError("Cannot decode uploaded image") from exc
        return self.save(
            image,
            course,
            event_id,
            force,
            path,
            {
                "source": "upload",
                "capture_started_at": time.time(),
                "capture_ms": (time.monotonic() - start) * 1000,
            },
        )
