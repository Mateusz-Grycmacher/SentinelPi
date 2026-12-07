"""Drawing detections and status on BGR frames."""

import cv2

from .alarm import INTRUSION

GREEN = (0, 255, 0)
RED = (0, 0, 255)
WHITE = (255, 255, 255)
YELLOW = (0, 255, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX


ORANGE = (0, 165, 255)


def _arming_label(status):
    """Text and colour of the arming state (ASCII only: OpenCV fonts have no Polish letters)."""
    mode = status["mode"]
    if mode == "DISARMED":
        return "DISARMED", GREEN
    if mode == "ARMING":
        return f"ARMING {status['exit_left']:.0f}s", ORANGE
    if status.get("entry_left") is not None:
        return f"ENTRY {status['entry_left']:.0f}s", RED
    return "ARMED", RED


def draw(
    frame,
    result,
    alarm,
    threshold,
    cam_fps,
    inf_fps,
    recording=False,
    pending=0,
    arming=None,
    motion=None,
    motion_alarm=False,
):
    h, w = frame.shape[:2]
    alarm_on = alarm.state == INTRUSION
    color = RED if alarm_on else GREEN

    if motion is not None:
        for xmin, ymin, xmax, ymax, _area in motion.boxes:
            cv2.rectangle(frame, (int(xmin * w), int(ymin * h)), (int(xmax * w), int(ymax * h)), YELLOW, 1)
        if motion_alarm:
            cv2.putText(frame, "MOTION", (w - 230, 110), FONT, 0.8, YELLOW, 2)
        elif motion.lighting:
            cv2.putText(frame, "light change", (w - 230, 110), FONT, 0.6, WHITE, 1)

    for xmin, ymin, xmax, ymax, score in result.boxes:
        p1 = (max(0, int(xmin * w)), max(0, int(ymin * h)))
        p2 = (min(w - 1, int(xmax * w)), min(h - 1, int(ymax * h)))
        cv2.rectangle(frame, p1, p2, color, 2)
        cv2.putText(frame, f"person {score:.0%}", (p1[0], max(p1[1] - 8, 20)), FONT, 0.6, color, 2)

    # Status panel
    x0, y0, x1, y1 = 10, 10, 340, 150
    roi = frame[y0:y1, x0:x1]
    roi[:] = (roi * 0.35).astype(roi.dtype)
    cv2.putText(frame, alarm.state, (25, 42), FONT, 0.9, color, 2)
    cv2.putText(frame, f"Person score: {result.person_score:.2f}", (25, 72), FONT, 0.6, WHITE, 2)
    cv2.putText(frame, f"Inference: {result.inference_ms:.1f} ms", (25, 98), FONT, 0.6, WHITE, 2)
    cv2.putText(frame, f"FPS cam {cam_fps:.1f} / inf {inf_fps:.1f}", (25, 124), FONT, 0.6, YELLOW, 2)

    # Score bar with threshold marker
    bx0, bx1, by = 25, 325, 138
    cv2.rectangle(frame, (bx0, by), (bx1, by + 6), WHITE, 1)
    cv2.rectangle(frame, (bx0, by), (bx0 + int((bx1 - bx0) * result.person_score), by + 6), color, -1)
    tx = bx0 + int((bx1 - bx0) * threshold)
    cv2.line(frame, (tx, by - 3), (tx, by + 9), YELLOW, 2)

    if recording:
        cv2.circle(frame, (w - 70, 30), 9, RED, -1)
        cv2.putText(frame, "REC", (w - 55, 38), FONT, 0.7, RED, 2)
    if arming is not None:
        text, arm_color = _arming_label(arming)
        cv2.putText(frame, text, (w - 230, 75), FONT, 0.8, arm_color, 2)
    if pending:
        cv2.putText(frame, f"upload queue: {pending}", (w - 230, h - 20), FONT, 0.6, YELLOW, 2)

    if alarm_on:
        cv2.rectangle(frame, (0, 0), (w - 1, h - 1), RED, 6)
    return frame
