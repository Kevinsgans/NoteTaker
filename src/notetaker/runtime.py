import json
import multiprocessing as mp
import threading
import time
import uuid
from queue import Empty

import psutil

from .camera import camera_worker
from .inference import InferenceRunner, model_descriptor
from .models import Metadata
from .storage import RequestConflict, SQLiteRepository
from .telemetry import event, provenance


class Runtime:
    def __init__(self, config):
        self.config = config
        self.model = model_descriptor(config)
        self.repo = SQLiteRepository(config.root, config.provider != "disabled")
        self.ctx = mp.get_context("spawn")
        self.stop = self.ctx.Event()
        self.commands = self.ctx.Queue(1)
        self.responses = self.ctx.Queue(1)
        self.statuses = self.ctx.Queue(1)
        self.preview_buffer = self.ctx.Array("B", 1024 * 1024, lock=False)
        self.preview_length = self.ctx.Value("i", 0)
        self.status = {
            "camera": "starting",
            "camera_source": config.camera,
            "model": config.provider,
            "storage": "starting",
        }
        self.results = {}
        self.condition = threading.Condition()
        self.command_lock = threading.Lock()
        self.active_command = None
        self.runner = InferenceRunner(config)
        self.camera = None
        self.threads = []

    def start(self):
        self.status["recovery"] = self.repo.recover()
        uploads = self.config.root / "uploads"
        if uploads.exists():
            for path in uploads.iterdir():
                if path.is_file():
                    path.unlink()
        self.status["storage"] = "ready"
        (self.config.root / "provenance.json").write_text(
            json.dumps(provenance(self.config), indent=2)
        )
        self.camera = self.ctx.Process(
            target=camera_worker,
            args=(
                self.config,
                self.commands,
                self.responses,
                self.statuses,
                self.preview_buffer,
                self.preview_length,
                self.stop,
            ),
            daemon=True,
        )
        self.camera.start()
        for target in (self._collect, self._inference, self._measure):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self.threads.append(thread)

    def _measure(self):
        from .telemetry import resources

        peak_app = peak_model = 0
        while not self.stop.is_set():
            try:
                processes = [psutil.Process()]
                for worker in (self.camera, self.runner.process):
                    if worker and worker.pid:
                        processes.append(psutil.Process(worker.pid))
                app_rss = sum(p.memory_info().rss for p in processes)
                model_rss = self.runner.server.rss() if self.runner.server else 0
                peak_app, peak_model = max(peak_app, app_rss), max(peak_model, model_rss)
                snapshot = {
                    **resources(),
                    "application_rss_bytes": app_rss,
                    "model_rss_bytes": model_rss,
                    "sampled_peak_application_rss_bytes": peak_app,
                    "sampled_peak_model_rss_bytes": peak_model,
                    "application_cpu_seconds": sum(sum(p.cpu_times()[:2]) for p in processes),
                    "memory_note": "RSS sums can include shared pages; GPU allocations are not added",
                }
                self.status["resources"] = snapshot
                event("resources", **snapshot)
            except (psutil.Error, OSError, ValueError):
                pass
            self.stop.wait(1)

    def _collect(self):
        while not self.stop.is_set():
            try:
                self.status.update(self.statuses.get(timeout=0.1))
            except Empty:
                pass
            if not self.camera.is_alive():
                self.status["camera"] = "stopped after bounded retries; restart service"
            try:
                while True:
                    response = self.responses.get_nowait()
                    with self.condition:
                        self.results[response["request_id"]] = response
                        if len(self.results) > 100:
                            self.results.pop(next(iter(self.results)))
                        self.condition.notify_all()
            except Empty:
                pass

    def _inference(self):
        if self.config.provider == "disabled":
            return
        consecutive_errors = 0
        while not self.stop.is_set():
            if consecutive_errors >= 3:
                self.status["model"] = "paused after three failures; retry a page to resume"
                self.stop.wait(0.25)
                if self.status.pop("resume_model", False):
                    consecutive_errors = 0
                continue
            if psutil.virtual_memory().available < self.config.inference_min_available_bytes:
                self.status["model"] = "paused: low available memory"
                self.stop.wait(1)
                continue
            job = None
            try:
                job = self.repo.claim(self.model)
                if job is None:
                    self.stop.wait(0.2)
                    continue
                self.status["model"] = "running"
                start = time.monotonic()
                result = self.runner.run(
                    self.config.root / job["corrected"], job["course"], self.stop
                )
                if "error" in result:
                    consecutive_errors += 1
                    self.repo.finish(job, error=result["error"])
                    self.status["model"] = result["error"]
                    event(
                        "inference_failed",
                        page_id=job["page_id"],
                        job_id=job["run_id"],
                        error=result["error"],
                    )
                else:
                    metrics = result["metrics"]
                    metrics.update(
                        {
                            "queue_ms": job["queue_ms"],
                            "inference_wall_ms": (time.monotonic() - start) * 1000,
                            "generation": job["generation"],
                            "attempt": job["attempts"] + 1,
                        }
                    )
                    captured = job["page_metrics"].get("capture_started_at")
                    if captured and job["initial_run"] and job["attempts"] == 0:
                        metrics["capture_to_searchable_ms"] = (time.time() - captured) * 1000
                    metrics["inference_to_index_ms"] = (time.monotonic() - start) * 1000
                    committed = self.repo.finish(job, Metadata(**result["metadata"]), metrics)
                    if committed:
                        event(
                            "inference_completed",
                            page_id=job["page_id"],
                            job_id=job["run_id"],
                            **metrics,
                        )
                    else:
                        event("inference_superseded", page_id=job["page_id"])
                    consecutive_errors = 0
                    self.status["model"] = "ready"
            except Exception as exc:
                self.status["storage"] = "error: " + type(exc).__name__
                event("worker_error", error=type(exc).__name__)
                if job is not None:
                    try:
                        self.repo.finish(job, error="Supervisor failure: " + type(exc).__name__)
                    except Exception:
                        pass  # Recovery reclaims the running job after storage becomes available.
                consecutive_errors += 1
                self.stop.wait(1)

    def command(self, action, timeout=30, **fields):
        if not self.command_lock.acquire(blocking=False):
            raise BlockingIOError("Capture processor is busy; retry shortly")
        try:
            return self._command(action, timeout, **fields)
        finally:
            self.command_lock.release()

    def _command(self, action, timeout=30, **fields):
        with self.condition:
            if self.active_command:
                if self.active_command not in self.results:
                    raise BlockingIOError("Previous capture operation is still running")
                self.results.pop(self.active_command)
                self.active_command = None
        request_id = fields.pop("request_id", None) or str(uuid.uuid4())
        self.commands.put({"action": action, "request_id": request_id, **fields}, timeout=1)
        self.active_command = request_id
        deadline = time.monotonic() + timeout
        with self.condition:
            while request_id not in self.results:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Camera request timed out; check recent pages before retrying"
                    )
                self.condition.wait(remaining)
            result = self.results.pop(request_id)
            self.active_command = None
        if result.get("conflict"):
            raise RequestConflict(result["error"])
        if "error" in result:
            raise ValueError(result["error"])
        return result

    def preview(self):
        with self.preview_length.get_lock():
            return bytes(self.preview_buffer[: self.preview_length.value])

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=4)
        self.runner.close()
        if self.camera:
            self.camera.join(timeout=3)
            if self.camera.is_alive():
                self.camera.terminate()
                self.camera.join(timeout=2)
            if self.camera.is_alive():
                self.camera.kill()
                self.camera.join(timeout=2)
        for queue in (self.commands, self.responses, self.statuses):
            queue.cancel_join_thread()
            queue.close()
        if not any(thread.is_alive() for thread in self.threads):
            if self.camera:
                self.camera.close()
            self.camera = self.commands = self.responses = self.statuses = None
            self.preview_buffer = self.preview_length = self.stop = None
            self.threads.clear()
