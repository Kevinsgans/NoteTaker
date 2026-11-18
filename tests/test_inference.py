import json
import sys
import types
from contextlib import contextmanager

import cv2
import pytest

from notetaker.config import Config
from notetaker.inference import HailoProvider


class Device:
    def release(self):
        pass


class Model:
    result = '{"title":"Eigenvectors","tags":["linear algebra"]}'
    clears = 0

    def __init__(self, device, path):
        pass

    @contextmanager
    def generate(self, **kwargs):
        assert kwargs["frames"][0].shape == (336, 336, 3)
        yield [self.result]

    def clear_context(self):
        Model.clears += 1

    def release(self):
        pass


@pytest.fixture
def fake_hailo(monkeypatch):
    monkeypatch.setitem(sys.modules, "hailo_platform", types.SimpleNamespace(VDevice=Device))
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", types.SimpleNamespace(VLM=Model))
    Model.clears = 0


def test_hailo_adapter_calls_and_validates(fake_hailo, tmp_path, page_image):
    path = tmp_path / "page.png"
    cv2.imwrite(str(path), page_image)
    provider = HailoProvider(Config(strategy="tiles"))
    try:
        metadata, metrics = provider.generate(path, "Math")
        assert metadata.title == "Eigenvectors"
        assert metrics["views"] == 5
        assert metrics["npu_only_ms"] is None
        assert Model.clears == 5
    finally:
        provider.close()


@pytest.mark.parametrize(
    "output",
    ["not JSON", '{"title":"x","tags":["" ]}', json.dumps({"title": "x", "tags": ["a"] * 6})],
)
def test_malformed_output_clears_context(fake_hailo, tmp_path, page_image, monkeypatch, output):
    monkeypatch.setattr(Model, "result", output)
    path = tmp_path / "page.png"
    cv2.imwrite(str(path), page_image)
    provider = HailoProvider(Config())
    try:
        with pytest.raises(ValueError):
            provider.generate(path, "Math")
        assert Model.clears == 1
    finally:
        provider.close()


def test_model_descriptor_records_config_and_artifact(tmp_path):
    import hashlib

    from notetaker.inference import model_descriptor

    model = tmp_path / "model.hef"
    model.write_bytes(b"test compiled artifact")
    config = Config(
        provider="hailo", model_path=str(model), model_id="qwen-vlm", model_revision="revision-2"
    )
    descriptor = model_descriptor(config)
    assert descriptor["id"] == "hailo/qwen-vlm@revision-2"
    assert descriptor["config_fingerprint"] == config.fingerprint()
    assert descriptor["model_sha256"] == hashlib.sha256(model.read_bytes()).hexdigest()
    assert descriptor["enabled"] and not descriptor["synthetic"]
    model.unlink()
    missing = model_descriptor(config)
    assert missing["model_sha256"] is None
    assert missing["model_file_error"] == "FileNotFoundError"
    assert model_descriptor(Config(provider="fake"))["synthetic"]
    assert not model_descriptor(Config())["enabled"]


@pytest.mark.parametrize("field", ["model_id", "model_revision"])
@pytest.mark.parametrize("value", ["", "two words", "a/b", "a@b", "x" * 101])
def test_config_rejects_ambiguous_model_identity(tmp_path, field, value):
    from notetaker.config import load_config

    path = tmp_path / "config.toml"
    path.write_text(f"{field}={json.dumps(value)}")
    with pytest.raises(ValueError):
        load_config(path)
