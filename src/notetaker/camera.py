import logging
import time
from pathlib import Path
from queue import Empty, Full

import cv2

from .storage import SQLiteRepository
from .telemetry import resources
from .vision import StabilityGate, warp


class ReplayCamera:
    def __init__(self, directory):
        self.files = sorted(
            p for p in Path(directory).glob("*") if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
        )
        if not self.files:
            raise ValueError("No replay images; run notetaker demo first or configure replay_dir")
        self.index = 0
        self.cached = None

    def preview(self):
        if self.cached is None:
            image = self.capture()
            ratio = min(1, 640 / image.shape[1])
            self.cached = cv2.resize(image, None, fx=ratio, fy=ratio)
        return self.cached

    def capture(self):
        image = cv2.imread(str(self.files[self.index]))
        if image is None:
            raise ValueError("Cannot read replay image")
        return image

    def next(self):
        self.index = (self.index + 1) % len(self.files)
        self.cached = None

    def close(self):
        pass


class WebcamCamera:
    def __init__(self, index=0):
        self.camera = cv2.VideoCapture(index)
        if not self.camera.isOpened():
            self.camera.release()
            raise ValueError("Webcam unavailable; check camera permission and device index")
        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
        self.camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def preview(self):
        ok, image = self.camera.read()
        if not ok or image is None:
            raise ValueError("Webcam disconnected or frame unavailable")
        return image

    def capture(self):
        return self.preview()

    def close(self):
        self.camera.release()


class PiCamera:
    def __init__(self):
        from libcamera import controls
        from picamera2 import Picamera2

        self.camera = Picamera2()
        self.preview_config = self.camera.create_preview_configuration(
            main={"size": (1280, 960), "format": "RGB888"}
        )
        self.still_config = self.camera.create_still_configuration(
            main={"size": self.camera.sensor_resolution, "format": "RGB888"}
        )
        self.camera.configure(self.preview_config)
        self.camera.set_controls({"AfMode": controls.AfModeEnum.Continuous})
        self.camera.start()

    def preview(self):
        # Picamera2 RGB888 memory order is BGR, matching OpenCV.
        return self.camera.capture_array("main")

    def capture(self):
        if not self.camera.autofocus_cycle():
            raise ValueError("Autofocus failed; reposition page or improve lighting")
        return self.camera.switch_mode_and_capture_array(self.still_config, "main")

    def close(self):
        self.camera.close()


def latest(queue, item):
    try:
        queue.put_nowait(item)
    except Full:
        try:
            queue.get_nowait()
        except Empty:
            return
        try:
            queue.put_nowait(item)
        except Full:
            pass


def camera_worker(config, commands, responses, statuses, preview_buffer, preview_length, stop):
    from .capture import CaptureService
    from .storage import RequestConflict

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cv2.setNumThreads(2)
    repo = SQLiteRepository(config.root, config.provider != "disabled")
    capture_service = CaptureService(config, repo)
    processor = capture_service.processor
    gate = StabilityGate(config.stable_seconds)
    source = None
    enabled = config.camera in {"replay", "picamera2"}
    course, automatic = config.course, config.auto_capture
    status = {"camera": "stopped", "course": course, "auto_capture": automatic}
    errors = 0
    try:
        while not stop.is_set():
            request = None
            try:
                try:
                    request = commands.get_nowait()
                except Empty:
                    pass
                if request:
                    action = request["action"]
                    result = {"ok": True}
                    if action == "start":
                        if source:
                            source.close()
                        source = None
                        enabled = True
                        errors = 0
                    elif action == "stop":
                        enabled = False
                        if source:
                            source.close()
                        source = None
                        status.update(camera="stopped", corners=None, quality=None, latched=False)
                        with preview_length.get_lock():
                            preview_length.value = 0
                    elif action == "settings":
                        course = request.get("course", course)
                        automatic = request.get("auto_capture", automatic)
                    elif action == "next" and isinstance(source, ReplayCamera):
                        source.next()
                        gate = StabilityGate(config.stable_seconds)
                    elif action == "import":
                        try:
                            page = capture_service.import_file(
                                request["path"],
                                request["course"],
                                request["request_id"],
                                request["force"],
                            )
                            result = {"page_id": page["id"]}
                            status["last_page"] = page["id"]
                        finally:
                            Path(request["path"]).unlink(missing_ok=True)
                    elif action == "rotate":
                        page = repo.rotate(request["page_id"], request["degrees"])
                        result = {"page_id": page["id"]}
                    elif action == "recrop":
                        page = repo.recrop(request["page_id"], request["corners"])
                        result = {"page_id": page["id"]}
                    elif action == "capture":
                        if source is None and not enabled:
                            raise ValueError("Start the camera before capturing")
                    if action != "capture":
                        responses.put({"request_id": request["request_id"], **result}, timeout=1)
                        request = None
                if enabled and source is None:
                    if config.camera == "picamera2":
                        source = PiCamera()
                    elif config.camera == "replay":
                        source = ReplayCamera(config.replay_dir)
                    else:
                        source = WebcamCamera(config.webcam_index)
                    status.pop("error", None)
                    gate = StabilityGate(config.stable_seconds)
                if source:
                    image = source.preview()
                    ratio = min(1, config.preview_width / image.shape[1])
                    preview = cv2.resize(image, None, fx=ratio, fy=ratio)
                    status["resolution"] = [image.shape[1], image.shape[0]]
                    del image
                    # Require the whole page for automatic capture. Still images
                    # can recover clipped corners without slowing down preview.
                    corners = processor.detect(preview, allow_clipped=False)
                    quality = (
                        processor.quality(warp(preview, corners)) if corners is not None else None
                    )
                    ready = gate.update(
                        corners, quality is not None and quality["acceptable"], preview
                    )
                    ok, jpg = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 75])
                    if ok and len(jpg) <= len(preview_buffer):
                        with preview_length.get_lock():
                            preview_buffer[: len(jpg)] = jpg.tobytes()
                            preview_length.value = len(jpg)
                    capture = request is not None and request["action"] == "capture"
                    if capture or (automatic and ready):
                        start = time.monotonic()
                        captured_at = time.time()
                        still = source.capture()
                        try:
                            page = capture_service.save(
                                still,
                                course,
                                request["request_id"] if capture else None,
                                capture and request.get("force", False),
                                allow_clipped=capture,
                                metrics={
                                    "capture_ms": (time.monotonic() - start) * 1000,
                                    "capture_started_at": captured_at,
                                    **resources(),
                                },
                            )
                        finally:
                            del still
                            gate.captured(preview)
                        status["last_page"] = page["id"]
                        status.pop("capture_error", None)
                        if capture:
                            responses.put(
                                {"request_id": request["request_id"], "page_id": page["id"]},
                                timeout=1,
                            )
                            request = None
                    status.update(
                        camera="ready",
                        corners=corners.tolist() if corners is not None else None,
                        quality=quality,
                        latched=gate.latched,
                        preview_size=[preview.shape[1], preview.shape[0]],
                    )
                    errors = 0
            except Exception as exc:
                message = type(exc).__name__ + ": " + str(exc)[:200]
                if request:
                    responses.put(
                        {
                            "request_id": request["request_id"],
                            "error": message,
                            "conflict": isinstance(exc, RequestConflict),
                        },
                        timeout=1,
                    )
                    status["capture_error"] = message
                else:
                    errors += 1
                    status.update(camera="error", error=message)
                    if source:
                        source.close()
                    source = None
                    if errors >= 3:
                        enabled = False
                        status["camera"] = "stopped after three failures; start camera to retry"
            status.update(course=course, auto_capture=automatic, updated=time.time())
            latest(statuses, status.copy())
            stop.wait(1 / config.preview_fps)
    finally:
        if source:
            source.close()
