import json
import time
import uuid
from types import SimpleNamespace

import cv2
import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from notetaker.app import create_app
from notetaker.auth import set_password
from notetaker.camera import ReplayCamera, WebcamCamera
from notetaker.capture import CaptureService
from notetaker.config import Config
from notetaker.models import Metadata
from notetaker.ollama import OllamaProvider
from notetaker.runtime import Runtime
from notetaker.storage import RequestConflict, SQLiteRepository


def make_photo(path, fmt="PNG", orientation=None):
    photo = Image.new("RGB", (160, 100), (240, 240, 240))
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    photo.save(path, format=fmt, exif=exif)
    return path


def test_import_orientation_source_thumbnail_and_conflict(tmp_path):
    config = Config(data_dir=str(tmp_path / "data"))
    repo = SQLiteRepository(config.root, False)
    service = CaptureService(config, repo)
    path = make_photo(tmp_path / "page.jpg", "JPEG", 6)
    original = path.read_bytes()
    event_id = str(uuid.uuid4())
    page = service.import_file(path, "Math", event_id, True)
    assert (config.root / page["source"]).read_bytes() == original
    normalized = cv2.imread(str(config.root / page["original"]))
    assert normalized.shape[:2] == (160, 100)
    assert Image.open(config.root / page["thumbnail"]).format == "JPEG"
    assert service.import_file(path, "Math", event_id, True)["id"] == page["id"]
    make_photo(path, "PNG")
    with pytest.raises(RequestConflict):
        service.import_file(path, "Math", event_id, True)
    assert len(repo.search()) == 1


def test_heic_import(tmp_path):
    path = make_photo(tmp_path / "photo.heic", "HEIF")
    config = Config(data_dir=str(tmp_path / "data"))
    repo = SQLiteRepository(config.root, False)
    page = CaptureService(config, repo).import_file(path, "Math", str(uuid.uuid4()), True)
    assert (config.root / page["source"]).read_bytes() == path.read_bytes()


def test_import_rejects_pixels_bytes_corrupt(tmp_path):
    path = make_photo(tmp_path / "page.png")
    repo = SQLiteRepository(tmp_path / "data", False)
    for config in (Config(image_max_pixels=10), Config(upload_max_bytes=10)):
        with pytest.raises(ValueError, match="limit"):
            CaptureService(config, repo).import_file(path, "Math", str(uuid.uuid4()), True)
    path.write_bytes(b"broken image")
    with pytest.raises(ValueError, match="decode"):
        CaptureService(Config(), repo).import_file(path, "Math", str(uuid.uuid4()), True)
    assert not repo.search()


@pytest.mark.parametrize(
    "stage,expected",
    [
        ("source.bin", False),
        ("thumbnail.jpg", False),
        ("manifest", True),
        ("rename", True),
        ("commit", True),
    ],
)
def test_import_recovery(tmp_path, page_image, stage, expected):
    repo = SQLiteRepository(tmp_path / "data", False)
    source = make_photo(tmp_path / "photo.png")

    def interrupt(name):
        if name == stage:
            raise RuntimeError("power loss")

    with pytest.raises(RuntimeError):
        repo.save(page_image, page_image, "Math", {}, source=source, fault=interrupt)
    repo.recover()
    assert bool(repo.search()) is expected
    if expected:
        page = repo.search()[0]
        assert (repo.root / page["source"]).read_bytes() == source.read_bytes()
        assert (repo.root / page["thumbnail"]).exists()


def test_corrupted_supplemental_file_not_recovered(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path / "data", False)

    def interrupt(name):
        if name == "manifest":
            raise RuntimeError()

    with pytest.raises(RuntimeError):
        repo.save(page_image, page_image, "Math", {}, fault=interrupt)
    staged = next((repo.root / "staging").iterdir())
    (staged / "thumbnail.jpg").write_bytes(b"corrupt")
    assert repo.recover()["incomplete"]
    assert not repo.search()


def test_recrop_supersedes_ai_and_updates_thumbnail(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    job = repo.claim()
    repo.edit(page["id"], "My title", ["mine"], "", "Math")
    changed = repo.recrop(page["id"], [(20, 20), (400, 20), (400, 400), (20, 400)])
    assert changed["thumbnail"] != page["thumbnail"]
    assert not repo.finish(job, Metadata(title="Late", tags=["late"]), {})
    assert repo.get(page["id"])["effective_title"] == "My title"


def test_upload_api_with_real_worker(tmp_path):
    config = Config(data_dir=str(tmp_path / "data"))
    config.root.mkdir(exist_ok=True)
    set_password(config.root / "auth.json", "test-password-long")
    runtime = Runtime(config)
    image = make_photo(tmp_path / "image.png").read_bytes()
    with TestClient(create_app(config, runtime)) as client:
        client.auth = ("notetaker", "test-password-long")
        fields = {"event_id": str(uuid.uuid4()), "course": "Math", "force": "true"}

        def upload(data=image):
            return client.post(
                "/api/import", data=fields, files={"image": ("page.png", data, "image/png")}
            )

        result = upload()
        assert result.status_code == 201, result.text
        page = result.json()
        assert page["inference_status"] == "disabled"
        assert upload().json()["id"] == page["id"]
        assert upload(b"different").status_code == 409
        rotation = f"/api/pages/{page['id']}/rotation"
        assert client.put(rotation, json={"degrees": 45}).status_code == 422
        rotated = client.put(rotation, json={"degrees": 180}).json()
        assert rotated["rotation"] == 180 and rotated["generation"] == 1
        assert rotated["inference_status"] == "disabled"
        assert client.put(rotation, json={"degrees": 180}).json()["generation"] == 1
        assert (
            client.get(f"/api/pages/{page['id']}/image/thumbnail").headers["content-type"]
            == "image/jpeg"
        )
        assert client.get(f"/api/pages/{page['id']}/image/source").content == image
        assert client.get("/api/status").json()["camera"] == "stopped"
        assert client.get("/api/preview").status_code == 503
        assert client.post("/api/import", data=fields).status_code == 422
        assert not list((config.root / "uploads").iterdir())


def test_upload_request_limit(tmp_path):
    config = Config(data_dir=str(tmp_path), upload_max_bytes=32)
    config.root.mkdir(exist_ok=True)
    set_password(config.root / "auth.json", "test-password-long")
    with TestClient(create_app(config)) as client:
        client.auth = ("notetaker", "test-password-long")
        response = client.post(
            "/api/import",
            data={"event_id": str(uuid.uuid4())},
            files={"image": ("big.png", b"x" * 70000)},
        )
        assert response.status_code == 413


def test_replay_preview_cached(tmp_path, page_image, monkeypatch):
    cv2.imwrite(str(tmp_path / "page.png"), page_image)
    source = ReplayCamera(tmp_path)
    original = cv2.imread
    calls = []

    def decode(path):
        calls.append(path)
        return original(path)

    monkeypatch.setattr(cv2, "imread", decode)
    assert source.preview().shape[1] == 640
    source.preview()
    assert len(calls) == 1
    source.next()
    source.preview()
    assert len(calls) == 2


def test_webcam_permission_and_disconnect(monkeypatch):
    class Camera:
        released = False
        opened = False

        def isOpened(self):
            return self.opened

        def release(self):
            self.released = True

        def set(self, *args):
            pass

        def read(self):
            return False, None

    device = Camera()
    monkeypatch.setattr(cv2, "VideoCapture", lambda _: device)
    with pytest.raises(ValueError, match="permission"):
        WebcamCamera()
    assert device.released
    device.opened = True
    camera = WebcamCamera()
    with pytest.raises(ValueError, match="disconnected"):
        camera.preview()
    camera.close()


def mock_ollama(monkeypatch, output='{"title":"Vectors","tags":["algebra"]}', missing=False):
    client_class = httpx.Client
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [] if missing else [{"name": "qwen2.5vl:3b", "digest": "sha256:abc"}]
                },
            )
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "test"})
        return httpx.Response(200, json={"response": output, "load_duration": 2000000})

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: client_class(transport=httpx.MockTransport(respond), **kwargs),
    )
    return requests


def test_ollama_provider_bounded_requests(tmp_path, monkeypatch):
    requests = mock_ollama(monkeypatch)
    path = tmp_path / "image.png"
    Image.new("RGB", (2000, 3000), "white").save(path)
    provider = OllamaProvider(Config(model_id="qwen2.5vl:3b", strategy="tiles"))
    try:
        metadata, metrics = provider.generate(path, "Math")
        assert metadata.title == "Vectors"
        assert metrics["views"] == 5
        assert metrics["model_digest"] == "sha256:abc"
        for size in metrics["input_dimensions"]:
            assert max(size) <= 1024
        for request in (r for r in requests if r.url.path == "/api/generate"):
            body = json.loads(request.content)
            assert len(body["images"]) == 1
            assert body["options"]["num_predict"] == 180
            assert body["keep_alive"] == "2m"
    finally:
        provider.close()


@pytest.mark.parametrize("bad", ["not json", '{"title":"x","tags":[""]}'])
def test_ollama_malformed(tmp_path, monkeypatch, bad):
    mock_ollama(monkeypatch, output=bad)
    provider = OllamaProvider(Config(model_id="qwen2.5vl:3b"))
    try:
        with pytest.raises(ValueError):
            provider.generate(make_photo(tmp_path / "image.png"), "Math")
    finally:
        provider.close()


def test_ollama_missing_model(monkeypatch):
    mock_ollama(monkeypatch, missing=True)
    with pytest.raises(ValueError, match="Model missing"):
        OllamaProvider(Config(model_id="qwen2.5vl:3b"))


def test_low_memory_leaves_job_queued(tmp_path, page_image, monkeypatch):
    import notetaker.runtime as module

    runtime = Runtime(Config(data_dir=str(tmp_path), provider="fake"))
    page = runtime.repo.save(page_image, page_image, "Math", {})
    monkeypatch.setattr(module.psutil, "virtual_memory", lambda: SimpleNamespace(available=1))

    class Stop:
        done = False

        def is_set(self):
            return self.done

        def wait(self, delay):
            self.done = True

    runtime.stop = Stop()
    runtime._inference()
    assert runtime.repo.get(page["id"])["inference_status"] == "queued"
    assert "low available memory" in runtime.status["model"]


def test_busy_after_command_timeout(tmp_path):
    runtime = Runtime(Config(data_dir=str(tmp_path)))
    with pytest.raises(TimeoutError):
        runtime.command("capture", timeout=0.001)
    with pytest.raises(BlockingIOError):
        runtime.command("capture")
    runtime.close()


def test_ollama_server_owns_only_its_process_group(monkeypatch):
    import signal

    import notetaker.ollama as module

    server = module.OllamaServer(Config())
    signals = []

    class Owned:
        pid = 123456

        def wait(self, timeout):
            return 0

    server.process = Owned()
    monkeypatch.setattr(module.os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    server.close()
    assert signals == [(123456, signal.SIGTERM), (123456, signal.SIGKILL)]
    assert server.process is None


def test_ollama_occupied_port_does_not_launch(monkeypatch):
    import notetaker.ollama as module

    class Port:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, address):
            raise OSError("occupied")

    monkeypatch.setattr(module.socket, "socket", lambda: Port())
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: pytest.fail("Must not launch"))
    server = module.OllamaServer(Config())
    with pytest.raises(OSError, match="occupied"):
        server.start(time.monotonic() + 1)
    assert server.process is None


def test_timeout_recycles_dedicated_server(tmp_path, monkeypatch):
    from test_runtime import hung_worker

    import notetaker.inference as module

    monkeypatch.setattr(module, "inference_worker", hung_worker)
    runner = module.InferenceRunner(Config(provider="ollama", inference_timeout=0.1))

    class Server:
        starts = 0
        closes = 0

        def start(self, *args):
            self.starts += 1

        def close(self):
            self.closes += 1

        def rss(self):
            return 0

    server = Server()
    runner.server = server
    try:
        assert runner.run(tmp_path / "unused", "Math")["error"] == "Inference timed out"
        assert runner.process is None
        assert server.starts == 1 and server.closes >= 2
    finally:
        runner.close()


def test_camera_failure_does_not_stop_upload_worker(tmp_path, monkeypatch):
    import multiprocessing as mp
    import queue
    import threading

    import notetaker.camera as module
    from notetaker.camera import camera_worker

    def unavailable(_):
        raise ValueError("Camera permission denied")

    monkeypatch.setattr(module, "WebcamCamera", unavailable)
    config = Config(data_dir=str(tmp_path / "data"), preview_fps=30)
    commands, responses, statuses = queue.Queue(1), queue.Queue(1), queue.Queue(1)
    stop = threading.Event()
    length = mp.get_context("spawn").Value("i", 0)
    thread = threading.Thread(
        target=camera_worker,
        args=(config, commands, responses, statuses, bytearray(1024 * 1024), length, stop),
    )
    thread.start()
    try:
        commands.put({"action": "start", "request_id": "start"})
        assert responses.get(timeout=3)["ok"]
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = statuses.get(timeout=1)
            if "three failures" in status["camera"]:
                break
        assert "three failures" in status["camera"]
        source = make_photo(tmp_path / "upload.png")
        commands.put(
            {
                "action": "import",
                "request_id": str(uuid.uuid4()),
                "path": str(source),
                "course": "Math",
                "force": True,
            }
        )
        result = responses.get(timeout=3)
        assert "page_id" in result
        assert not source.exists()
    finally:
        stop.set()
        thread.join(timeout=3)
    assert not thread.is_alive()


def test_disk_full_does_not_acknowledge_save(tmp_path, page_image, monkeypatch):
    import errno

    import notetaker.storage as module

    repo = SQLiteRepository(tmp_path / "data", False)
    saved = repo.save(page_image, page_image, "Math", {})

    def full(*args):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(module, "durable_write", full)
    with pytest.raises(OSError):
        repo.save(page_image, page_image, "Math", {})
    assert [p["id"] for p in repo.search()] == [saved["id"]]


def test_rotation_survives_recrop_and_restart(tmp_path, page_image):
    import numpy as np

    from notetaker.vision import warp

    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    job = repo.claim()
    repo.edit(page["id"], "Eigenvectors", ["algebra"], "Reviewed", "Math")
    rotated = repo.rotate(page["id"], 90)
    assert not repo.finish(job, Metadata(title="Obsolete"), {})
    assert rotated["inference_status"] == "queued"
    assert rotated["thumbnail"] != page["thumbnail"]
    assert rotated["effective_title"] == "Eigenvectors"
    assert repo.search("algebra")[0]["id"] == page["id"]
    np.testing.assert_array_equal(
        cv2.imread(str(tmp_path / rotated["corrected"])), np.rot90(page_image, -1)
    )
    restored = repo.rotate(page["id"], 0)
    np.testing.assert_array_equal(cv2.imread(str(tmp_path / restored["corrected"])), page_image)
    repo.rotate(page["id"], 270)
    corners = [[120, 40], [690, 40], [690, 560], [120, 560]]
    repo.recrop(page["id"], corners)
    saved = SQLiteRepository(tmp_path).get(page["id"])
    assert saved["rotation"] == 270
    np.testing.assert_array_equal(
        cv2.imread(str(tmp_path / saved["corrected"])), np.rot90(warp(page_image, corners))
    )
    np.testing.assert_array_equal(cv2.imread(str(tmp_path / saved["original"])), page_image)
