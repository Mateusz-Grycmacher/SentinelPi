from types import SimpleNamespace

import numpy as np

from app import overlay
from app.alarm import CLEAR, INTRUSION
from app.detector import Result


def draw(state, **kw):
    frame = np.zeros((480, 640, 3), np.uint8)
    result = Result(0.7, [(0.1, 0.2, 0.5, 0.9, 0.7), (-0.2, -0.1, 1.3, 1.2, 0.6)], inference_ms=12.0)
    out = overlay.draw(frame, result, SimpleNamespace(state=state), 0.5, 15.0, 15.0, **kw)
    assert out is frame
    return frame


def test_clear_frame_has_green_boxes_and_no_border():
    frame = draw(CLEAR)
    assert (frame[200, int(0.1 * 640)] == overlay.GREEN).all()  # left edge of the first box
    assert not (frame[479, 320] == overlay.RED).all()


def test_intrusion_frame_has_red_border():
    frame = draw(INTRUSION)
    assert (frame[479, 320] == overlay.RED).all()
    assert (frame[200, int(0.1 * 640)] == overlay.RED).all()


def test_rec_and_queue_indicators():
    plain = draw(CLEAR)
    marked = draw(CLEAR, recording=True, pending=3)
    assert (marked[30, 640 - 70] == overlay.RED).all()
    assert (marked[440:470, 400:640] != plain[440:470, 400:640]).any()
