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


def test_arming_label():
    assert overlay._arming_label({"mode": "DISARMED", "exit_left": 0, "entry_left": None}) == (
        "DISARMED",
        overlay.GREEN,
    )
    assert overlay._arming_label({"mode": "ARMING", "exit_left": 41.6, "entry_left": None})[0] == "ARMING 42s"
    assert overlay._arming_label({"mode": "ARMED", "exit_left": 0, "entry_left": None}) == ("ARMED", overlay.RED)
    assert overlay._arming_label({"mode": "ARMED", "exit_left": 0, "entry_left": 12.2})[0] == "ENTRY 12s"


def test_arming_state_is_drawn():
    plain = draw(CLEAR)
    marked = draw(CLEAR, arming={"mode": "ARMED", "exit_left": 0, "entry_left": None})
    assert (marked[50:85, 400:640] != plain[50:85, 400:640]).any()


def test_motion_regions_and_label():
    from app.motion import MotionResult

    plain = draw(CLEAR)
    moved = MotionResult(moving=True, area=0.1, boxes=[(0.7, 0.6, 0.9, 0.9, 0.1)])
    marked = draw(CLEAR, motion=moved, motion_alarm=True)
    assert (marked[int(0.6 * 480), int(0.8 * 640)] == overlay.YELLOW).all()  # top edge of the region
    assert (marked[90:120, 400:640] != plain[90:120, 400:640]).any()  # "MOTION"
