import cv2
import numpy as np
import pytest

from notetaker.config import Config
from notetaker.inference import inputs
from notetaker.vision import OpenCVProcessor, StabilityGate, warp


def test_detect_rectify_and_reject_blur(page_image):
    processor = OpenCVProcessor(Config())
    result = processor.process(page_image)
    assert result["quality"]["acceptable"]
    assert result["corrected"].shape[0] > 500
    assert result["corrected"].shape[1] > 550
    with pytest.raises(ValueError):
        processor.process(cv2.GaussianBlur(page_image, (51, 51), 15))


def test_manual_capture_and_corner_validation(page_image):
    processor = OpenCVProcessor(Config())
    empty = np.zeros_like(page_image)
    with pytest.raises(ValueError, match="No page"):
        processor.process(empty)
    assert processor.process(empty, force=True)["quality"]["acceptable"] is False
    with pytest.raises(ValueError):
        warp(page_image, [[-1, 0], [700, 0], [700, 500], [0, 500]])


def test_gate_stability_rearming_and_cumulative_drift(page_image):
    corners = np.float32([[120, 40], [690, 40], [690, 560], [120, 560]])
    gate = StabilityGate(0.75)
    assert not gate.update(corners, True, page_image, now=0)
    assert not gate.update(corners, True, page_image, now=0.74)
    assert gate.update(corners, True, page_image, now=0.75)
    gate.captured(page_image)
    assert not gate.update(corners, True, page_image, now=1.8)
    assert not gate.update(None, False, page_image, now=2)
    assert not gate.update(None, False, page_image, now=2.6)
    assert not gate.latched
    assert not gate.update(corners, True, page_image, now=3)
    assert not gate.update(corners + 30, True, page_image, now=3.8)


def test_model_inputs_preserve_entire_page_and_tiles(page_image):
    frames = list(inputs(page_image, "tiles", 336))
    assert len(frames) == 5
    assert all(f.shape == (336, 336, 3) and f.dtype == np.uint8 for f in frames)
    assert (frames[0][0] == 255).all()


@pytest.mark.parametrize("rotation", [0, 1, 2, 3])
def test_clipped_page_recovered_without_inventing_content(rotation):
    image = np.full((800, 600, 3), (45, 65, 82), np.uint8)
    corners = np.int32([[25, 40], [545, -30], [610, 740], [60, 820]])
    cv2.fillConvexPoly(image, corners, (205, 210, 215))
    for y in range(100, 720, 40):
        cv2.putText(image, "Probability and statistics", (85, y), 0, 0.7, (25, 30, 120), 2)
    image = np.ascontiguousarray(np.rot90(image, rotation))
    processor = OpenCVProcessor(Config())
    assert processor.detect(image, allow_clipped=False) is None
    with pytest.raises(ValueError, match="No page"):
        processor.process(image, allow_clipped=False)
    result = processor.process(image)
    assert result["quality"]["estimated_corners"]
    corrected = result["corrected"]
    assert np.mean(corrected[:, :, 0] < 90) < 0.08
    assert np.any(np.all(corrected == 255, axis=2))
    if rotation == 0:
        assert np.max(np.abs(np.array(result["corners"]) - corners)) < 8
    with pytest.raises(ValueError, match="outside"):
        warp(image, result["corners"])


def test_two_edges_are_insufficient_to_estimate_page():
    image = np.full((600, 800, 3), 40, np.uint8)
    cv2.rectangle(image, (45, 40), (799, 599), (210, 210, 210), -1)
    assert OpenCVProcessor(Config()).detect(image) is None
