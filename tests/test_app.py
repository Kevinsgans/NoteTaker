import uuid

from fastapi.testclient import TestClient

from notetaker.app import create_app
from notetaker.auth import set_password
from notetaker.config import Config
from notetaker.storage import SQLiteRepository


class StubRuntime:
    def __init__(self, root):
        self.repo = SQLiteRepository(root)
        self.status = {"camera": "test"}

    def start(self):
        pass

    def close(self):
        pass


def test_auth_metadata_search_and_cross_origin(tmp_path, page_image):
    config = Config(data_dir=str(tmp_path))
    set_password(tmp_path / "auth.json", "test-password-long")
    runtime = StubRuntime(tmp_path)
    page = runtime.repo.save(page_image, page_image, "Math", {})
    with TestClient(create_app(config, runtime)) as client:
        assert client.get("/api/status").status_code == 401
        client.auth = ("notetaker", "test-password-long")
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/api/status").json()["camera"] == "test"
        body = {
            "title": "Eigenvectors",
            "tags": ["algebra"],
            "description": "notes",
            "course": "Math",
        }
        path = "/api/pages/" + page["id"] + "/metadata"
        assert (
            client.put(path, json=body, headers={"origin": "http://evil.test"}).status_code == 403
        )
        assert client.put(path, json=body).status_code == 200
        assert client.get("/api/pages?q=eigenvectors").json()[0]["id"] == page["id"]
        assert client.get("/api/pages/" + page["id"] + "/image/original").status_code == 200
        assert client.get("/api/pages/" + str(uuid.uuid4())).status_code == 404
        body["tags"] = ["a" * 61]
        assert client.put(path, json=body).status_code == 422


def test_async_inference_contract_and_idempotency(tmp_path, page_image):
    config = Config(data_dir=str(tmp_path), provider="fake")
    set_password(tmp_path / "auth.json", "test-password-long")
    runtime = StubRuntime(tmp_path)
    page = runtime.repo.save(page_image, page_image, "Math", {})
    with TestClient(create_app(config, runtime)) as client:
        assert client.get("/api/models").status_code == 401
        assert client.get("/api/openapi.json").status_code == 401
        client.auth = ("notetaker", "test-password-long")
        model = client.get("/api/models").json()[0]
        body = {"request_id": str(uuid.uuid4()), "model_id": model["id"]}
        path = "/api/pages/" + page["id"] + "/inference"
        response = client.post(path, json=body)
        assert response.status_code == 202
        first = response.json()
        assert response.headers["location"] == "/api/jobs/" + first["id"]
        assert first["status"] == "queued"
        assert first["model"] is None
        claimed = runtime.repo.claim(model)
        from notetaker.models import Metadata

        runtime.repo.finish(claimed, Metadata(title="Completed"), {"latency_ms": 12})
        polled = client.get(response.headers["location"]).json()
        assert polled["metadata"]["title"] == "Completed"
        assert polled["model"]["id"] == model["id"]
        assert client.post(path, json=body).json()["id"] == first["id"]
        body["model_id"] = "unknown"
        assert client.post(path, json=body).status_code == 409
        body["request_id"] = str(uuid.uuid4())
        assert client.post(path, json=body).status_code == 404
        assert client.post(path, json={"model_id": model["id"]}).status_code == 422
        assert client.get("/api/jobs/" + str(uuid.uuid4())).status_code == 404
        schema = client.get("/api/openapi.json").json()
        assert "InferenceJob" in schema["components"]["schemas"]
        assert "InferenceRequest" in schema["components"]["schemas"]


def test_disabled_model_rejects_inference_request(tmp_path, page_image):
    config = Config(data_dir=str(tmp_path), provider="disabled")
    set_password(tmp_path / "auth.json", "test-password-long")
    runtime = StubRuntime(tmp_path)
    page = runtime.repo.save(page_image, page_image, "Math", {})
    with TestClient(create_app(config, runtime)) as client:
        client.auth = ("notetaker", "test-password-long")
        model_id = client.get("/api/models").json()[0]["id"]
        response = client.post(
            "/api/pages/" + page["id"] + "/inference",
            json={"request_id": str(uuid.uuid4()), "model_id": model_id},
        )
        assert response.status_code == 409
        with runtime.repo.connection() as db:
            assert db.execute("SELECT count(*) FROM inference_requests").fetchone()[0] == 0
