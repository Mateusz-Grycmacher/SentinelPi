import cv2
import numpy as np
import pytest

from app.motion import MotionDetector, MotionResult

H, W = 360, 640
RNG = np.random.default_rng(0)


def room():
    """Textured scene with a flat wall on the left."""
    base = cv2.GaussianBlur(RNG.uniform(40, 200, (H // 8, W // 8)).astype(np.float32), (0, 0), 1.5)
    base = cv2.resize(base, (W, H), interpolation=cv2.INTER_CUBIC)
    for _ in range(12):
        x, y = int(RNG.integers(0, W - 100)), int(RNG.integers(0, H - 75))
        cv2.rectangle(base, (x, y), (x + 90, y + 60), float(RNG.uniform(30, 220)), -1)
    base[:, :150] = 120
    return base


BASE = room()
YY, XX = np.mgrid[0:H, 0:W]


def frame(img, noise=3.0):
    grey = np.clip(img + RNG.normal(0, noise, img.shape), 0, 255).astype(np.uint8)
    return np.dstack([grey] * 3)


def person(x, img=BASE, shade=60):
    f = img.copy()
    cv2.rectangle(f, (x, 100), (x + 80, 325), shade, -1)
    cv2.circle(f, (x + 40, 75), 25, shade + 40, -1)
    return f


def run(frames, background=BASE):
    detector = MotionDetector()
    for _ in range(20):
        detector.update(frame(background))
    return [detector.update(f) for f in frames]


def moving(results):
    return sum(r.moving for r in results)


def max_streak(results):
    best = streak = 0
    for r in results:
        streak = streak + 1 if r.moving else 0
        best = max(best, streak)
    return best


def test_static_scene_with_sensor_noise():
    assert moving(run([frame(BASE) for _ in range(30)])) == 0


@pytest.mark.parametrize(
    "name, img",
    [
        ("brighter x2, clipped", BASE * 2.0),
        ("darker x0.3", BASE * 0.3),
        ("brightness offset", BASE + 60),
        ("smooth spot of light", BASE * (1 + 1.2 * np.exp(-(((XX - 450) / 125) ** 2 + ((YY - 150) / 100) ** 2)))),
        ("gradual darkening", BASE * (np.clip((XX - 250) / 150, 0, 1) * 0.6 + 0.4)),
        ("headlights saturate a patch", np.where((XX > 350) & (XX < 550) & (YY > 50) & (YY < 200), 255, BASE)),
    ],
)
def test_lighting_changes_are_not_motion(name, img):
    results = run([frame(img) for _ in range(30)])
    assert max_streak(results) < 3, name  # the alarm needs 3 motion frames in a row


def test_light_switched_on_in_a_dark_room():
    results = run([frame(BASE) for _ in range(30)], background=BASE * 0.12)
    assert moving(results) == 0 and results[0].lighting


def test_single_flash_is_ignored():
    results = run([frame(BASE)] * 3 + [frame(np.full_like(BASE, 255))] + [frame(BASE)] * 5)
    assert moving(results) == 0


@pytest.mark.parametrize("shade", [60, 200])
def test_walking_person_is_motion(shade):
    results = run([frame(person(50 + 15 * i, shade=shade)) for i in range(30)])
    assert moving(results) == 30
    box = results[10].boxes[0]
    assert 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1 and box[4] >= 0.005


def test_person_in_a_dim_room():
    dim = BASE * 0.3
    assert moving(run([frame(person(50 + 15 * i, img=dim) * 1.0) for i in range(30)], background=dim)) >= 28


def test_small_object_is_ignored():
    frames = []
    for i in range(30):
        f = BASE.copy()
        cv2.circle(f, (300 + 3 * i, 200), 3, 0, -1)
        frames.append(frame(f))
    assert moving(run(frames)) == 0


def test_object_that_stays_is_learnt():
    still = person(300)
    results = run([frame(still) for _ in range(150)])
    assert results[0].moving and not any(r.moving for r in results[-20:])


def test_warmup_and_resolution_change():
    detector = MotionDetector(warmup=5)
    assert detector.update(frame(BASE)) == MotionResult()
    for _ in range(5):
        assert not detector.update(frame(person(300))).moving  # still settling
    assert detector.update(frame(person(100))).moving
    small = np.zeros((120, 160, 3), np.uint8)
    assert detector.update(small) == MotionResult()  # new size: background restarts
