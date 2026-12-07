import threading

import numpy as np
import pytest

from app.camera import _ThreadedCamera, create_camera
from app.config import Config


class FakeCamera(_ThreadedCamera):
    def __init__(self, frames, fail=None):
        super().__init__()
        self.frames = list(frames)
        self.fail = fail
        self.release = threading.Event()
        self.closed = False

    def _open(self):
        pass

    def _grab(self):
        self.release.wait(2)
        self.release.clear()
        if self.fail and not self.frames:
            raise self.fail
        return self.frames.pop(0) if self.frames else None

    def _close(self):
        self.closed = True


def frame(value):
    return np.full((2, 2, 3), value, np.uint8)


def test_read_returns_newer_frames_in_order():
    cam = FakeCamera([frame(1), frame(2)]).start()
    try:
        cam.release.set()
        seq, img = cam.read(0)
        assert (seq, img[0, 0, 0]) == (1, 1)
        cam.release.set()
        seq, img = cam.read(seq)
        assert (seq, img[0, 0, 0]) == (2, 2)
    finally:
        cam.release.set()
        cam.stop()
    assert cam.closed


def test_read_times_out_without_new_frame():
    cam = FakeCamera([frame(1), frame(2)]).start()
    try:
        cam.release.set()
        seq, _ = cam.read(0)
        with pytest.raises(TimeoutError):
            cam.read(seq, timeout=0.1)
    finally:
        cam.release.set()
        cam.stop()


def test_end_of_stream_is_an_error():
    cam = FakeCamera([]).start()
    cam.release.set()
    with pytest.raises(RuntimeError, match="no frame"):
        cam.read(0)
    cam.stop()


def test_grab_exception_is_reported_to_reader():
    cam = FakeCamera([], fail=OSError("unplugged")).start()
    cam.release.set()
    with pytest.raises(RuntimeError, match="unplugged"):
        cam.read(0)
    cam.stop()


def test_unknown_camera_source():
    with pytest.raises(ValueError, match="CAMERA_SOURCE"):
        create_camera(Config(camera_source="usb"))
