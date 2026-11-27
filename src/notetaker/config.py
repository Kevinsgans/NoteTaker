import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: str = "data"
    camera: str = "upload"
    replay_dir: str = "evaluation/replay"
    provider: str = "disabled"
    model_id: str = "note-metadata"
    model_revision: str = "unversioned"
    model_path: str = ""
    model_size: int = 336
    strategy: str = "full"
    course: str = "Unsorted"
    auto_capture: bool = False
    stable_seconds: float = 0.75
    blur_min: float = 45.0
    brightness_min: float = 45.0
    brightness_max: float = 250.0
    inference_timeout: float = 60.0
    preview_width: int = 640
    webcam_index: int = 0
    preview_fps: float = 5.0
    upload_max_bytes: int = 25 * 1024 * 1024
    image_max_pixels: int = 24_000_000
    ollama_port: int = 11435
    ollama_image_size: int = 1024
    inference_min_available_bytes: int = 3 * 1024**3
    port: int = 8000
    host: str = "127.0.0.1"

    @property
    def root(self) -> Path:
        return Path(self.data_dir).resolve()

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def load_config(path: str | Path) -> Config:
    with open(path, "rb") as f:
        config = Config(**tomllib.load(f))
    if config.camera not in {"upload", "webcam", "replay", "picamera2"}:
        raise ValueError("camera must be upload, webcam, replay, or picamera2")
    if config.provider not in {"disabled", "fake", "hailo", "ollama"}:
        raise ValueError("provider must be disabled, fake, hailo, or ollama")
    for name in ("model_id", "model_revision"):
        value = getattr(config, name)
        if not isinstance(value, str) or not value.strip() or len(value) > 100:
            raise ValueError(f"{name} must contain 1–100 characters")
        if any(character.isspace() or character in "/@" for character in value):
            raise ValueError(f"{name} cannot contain whitespace, / or @")
    if config.strategy not in {"full", "tiles"}:
        raise ValueError("strategy must be full or tiles")
    if config.inference_timeout <= 0 or config.stable_seconds <= 0:
        raise ValueError("timeouts must be positive")
    if not 160 <= config.preview_width <= 1280 or not 32 <= config.model_size <= 2048:
        raise ValueError("unsupported preview or model size")
    if config.brightness_min >= config.brightness_max:
        raise ValueError("brightness_min must be below brightness_max")
    if not 0 < config.preview_fps <= 30 or config.webcam_index < 0:
        raise ValueError("invalid camera limits")
    if config.upload_max_bytes <= 0 or config.image_max_pixels <= 0:
        raise ValueError("image limits must be positive")
    if not 1024 <= config.ollama_port <= 65535 or not 224 <= config.ollama_image_size <= 2048:
        raise ValueError("invalid Ollama settings")
    if config.inference_min_available_bytes < 0:
        raise ValueError("available-memory threshold cannot be negative")
    return config
