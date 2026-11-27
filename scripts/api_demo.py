"""Exercise the authenticated inference API using an isolated replay service."""

import base64
import json
import logging
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from notetaker.auth import set_password
from notetaker.cli import demo
from notetaker.telemetry import event


def request(address, password, path, body=None, method=None):
    proof = base64.b64encode(("notetaker:" + password).encode()).decode()
    payload = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Basic " + proof}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    with urlopen(
        Request(address + path, data=payload, headers=headers, method=method), timeout=10
    ) as response:
        return response.status, response.headers, json.load(response)


def await_job(address, password, path):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        _, _, job = request(address, password, path)
        if job["status"] == "completed":
            return job
        if job["status"] in {"failed", "superseded", "disabled"}:
            raise RuntimeError("Demo inference ended with " + job["status"])
        time.sleep(0.1)
    raise TimeoutError("Demo inference did not complete within 20 seconds")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    output = Path("data/api-demo").resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="notetaker-api-") as directory:
        root = Path(directory)
        demo(root / "replay")
        (root / "notes").mkdir()
        password = secrets.token_urlsafe(24)
        set_password(root / "notes" / "auth.json", password)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        config = root / "config.toml"
        config.write_text(
            f"data_dir={json.dumps(str(root / 'notes'))}\n"
            f"replay_dir={json.dumps(str(root / 'replay'))}\n"
            'camera="replay"\nprovider="fake"\nmodel_revision="demo-v1"\n'
            f"port={port}\n",
            encoding="utf-8",
        )
        with (output / "server.log").open("w") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "notetaker.cli", "--config", str(config), "serve"],
                stdout=log,
                stderr=log,
            )
            try:
                address = f"http://127.0.0.1:{port}"
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise RuntimeError("Demo service exited; inspect data/api-demo/server.log")
                    try:
                        _, _, health = request(address, password, "/api/status")
                        if health["camera"] == "ready":
                            break
                    except (HTTPError, URLError, OSError):
                        pass
                    time.sleep(0.1)
                else:
                    raise TimeoutError("Demo camera did not become ready within 20 seconds")
                _, _, models = request(address, password, "/api/models")
                model = next(model for model in models if model["synthetic"] and model["enabled"])
                _, _, page = request(
                    address, password, "/api/capture", {"event_id": str(uuid.uuid4())}
                )
                inference = {"request_id": str(uuid.uuid4()), "model_id": model["id"]}
                code, headers, submitted = request(
                    address, password, f"/api/pages/{page['id']}/inference", inference
                )
                if code != 202:
                    raise RuntimeError("Inference submission did not return HTTP 202")
                job_path = headers["Location"]
                result = await_job(address, password, job_path)
                _, _, replayed = request(
                    address, password, f"/api/pages/{page['id']}/inference", inference
                )
                if replayed["id"] != submitted["id"]:
                    raise RuntimeError("Idempotent request returned a different inference job")
                corrections = {
                    "title": "Reviewed eigenvector notes",
                    "tags": ["linear algebra"],
                    "description": "Synthetic demonstration of reviewed metadata.",
                    "course": "Linear algebra",
                }
                request(
                    address,
                    password,
                    f"/api/pages/{page['id']}/metadata",
                    corrections,
                    method="PUT",
                )
                _, _, second = request(
                    address,
                    password,
                    f"/api/pages/{page['id']}/inference",
                    {**inference, "request_id": str(uuid.uuid4())},
                )
                await_job(address, password, f"/api/jobs/{second['id']}")
                _, _, found = request(address, password, "/api/pages?q=eigenvector")
                if len(found) != 1 or found[0]["effective_title"] != corrections["title"]:
                    raise RuntimeError("Reviewed title did not survive model regeneration")
                _, _, schema = request(address, password, "/api/openapi.json")
                if "/api/jobs/{job_id}" not in schema["paths"]:
                    raise RuntimeError("Inference job endpoint is missing from OpenAPI")
                report = {
                    "synthetic": True,
                    "model": model,
                    "job": result,
                    "request_replayed": replayed["id"] == submitted["id"],
                    "manual_title_preserved": found[0]["effective_title"] == corrections["title"],
                    "authenticated_openapi": True,
                }
                (output / "report.json").write_text(
                    json.dumps(report, indent=2) + "\n", encoding="utf-8"
                )
                event("api_demo_completed", synthetic=True, report=str(output / "report.json"))
            finally:
                server.terminate()
                try:
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    main()
