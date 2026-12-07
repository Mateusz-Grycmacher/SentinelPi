from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app import detector
from app.config import Config
from app.detector import PersonClassifier, Result, RotationTTA, SSDPersonDetector, _unrotate_box


def mask_box(mask):
    """Normalized (xmin, ymin, xmax, ymax) of the non-zero area, pixel edges included."""
    ys, xs = np.nonzero(mask)
    h, w = mask.shape
    return xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_unrotate_box_matches_cv2_rotation(angle):
    mask = np.zeros((60, 100), np.uint8)
    mask[10:25, 20:70] = 255  # off-center, non-square: catches swapped axes
    rotated = cv2.rotate(mask, detector._ROTATE[angle])
    box = _unrotate_box((*mask_box(rotated), 0.7), angle)
    assert box[:4] == pytest.approx(mask_box(mask))
    assert box[4] == 0.7


def test_unrotate_box_without_rotation_is_identity():
    box = (0.1, 0.2, 0.3, 0.4, 0.9)
    assert _unrotate_box(box, 0) == box


class FakeModel:
    """Returns a different result for the upright and the rotated (portrait) frame."""

    input_size = (300, 300)

    def __init__(self):
        self.shapes = []

    def predict(self, frame):
        self.shapes.append(frame.shape)
        if frame.shape[0] < frame.shape[1]:  # landscape = original frame
            return Result(0.2, [(0.0, 0.0, 0.5, 0.5, 0.2)], inference_ms=10)
        return Result(0.8, [(0.0, 0.0, 0.5, 0.5, 0.8)], inference_ms=12)


def test_rotation_tta_takes_max_and_maps_boxes_back():
    model = FakeModel()
    tta = RotationTTA(model, [90, 45])  # 45 is not supported and ignored
    result = tta.predict(np.zeros((60, 100, 3), np.uint8))
    assert model.shapes == [(60, 100, 3), (100, 60, 3)]
    assert result.person_score == 0.8
    assert result.inference_ms == 22
    assert result.boxes == [(0.0, 0.0, 0.5, 0.5, 0.2), _unrotate_box((0.0, 0.0, 0.5, 0.5, 0.8), 90)]
    assert tta.input_size == (300, 300)  # attributes of the wrapped model are exposed


def bare(cls, **attrs):
    """Instance without __init__ (which needs a real Edge TPU)."""
    obj = object.__new__(cls)
    obj._set_input = lambda frame: None
    obj._invoke = lambda: 1.5
    obj.__dict__.update(attrs)
    return obj


class FakeInterpreter:
    def __init__(self, output, scale=0.0, zero_point=0):
        self.output = np.asarray(output)
        self.quant = (scale, zero_point)

    def get_output_details(self):
        return [{"index": 0, "quantization": self.quant}]

    def get_tensor(self, index):
        return self.output


FRAME = np.zeros((10, 10, 3), np.uint8)


@pytest.mark.parametrize(
    "output, scale, zero_point, expected",
    [
        (np.array([[192]], np.uint8), 1 / 256, 0, 0.75),  # quantized sigmoid
        (np.array([[-64]], np.int8), 1 / 256, -128, 0.25),  # int8 with zero point
        (np.array([[0.1, 0.9]], np.float32), 0.0, 0, 0.9),  # float softmax, person = index 1
        (np.array([[1.7]], np.float32), 0.0, 0, 1.0),  # clipped to [0, 1]
    ],
)
def test_classifier_score(output, scale, zero_point, expected):
    clf = bare(PersonClassifier, interpreter=FakeInterpreter(output, scale, zero_point), person_index=1)
    result = clf.predict(FRAME)
    assert result.person_score == pytest.approx(expected)
    assert result.boxes == []
    assert result.inference_ms == 1.5


def obj(cls_id, score, xmin, ymin, xmax, ymax):
    return SimpleNamespace(id=cls_id, score=score, bbox=SimpleNamespace(xmin=xmin, ymin=ymin, xmax=xmax, ymax=ymax))


def test_ssd_keeps_only_people_and_normalizes(monkeypatch):
    objects = [obj(0, 0.6, 30, 60, 150, 300), obj(17, 0.95, 0, 0, 10, 10), obj(0, 0.4, 0, 0, 300, 150)]
    monkeypatch.setattr(detector.detect, "get_objects", lambda interpreter, threshold: objects)
    ssd = bare(SSDPersonDetector, interpreter=None, input_size=(300, 300), box_threshold=0.3)
    result = ssd.predict(FRAME)
    assert result.person_score == pytest.approx(0.6)
    assert result.boxes == [
        pytest.approx((0.1, 0.2, 0.5, 1.0, 0.6)),
        pytest.approx((0.0, 0.0, 1.0, 0.5, 0.4)),
    ]


def test_ssd_without_people_scores_zero(monkeypatch):
    monkeypatch.setattr(detector.detect, "get_objects", lambda interpreter, threshold: [obj(17, 0.9, 0, 0, 1, 1)])
    ssd = bare(SSDPersonDetector, interpreter=None, input_size=(300, 300), box_threshold=0.3)
    assert ssd.predict(FRAME).person_score == 0.0


@pytest.fixture
def fake_models(monkeypatch):
    monkeypatch.setattr(detector, "SSDPersonDetector", lambda path: ("ssd", path))
    monkeypatch.setattr(detector, "PersonClassifier", lambda path: ("classifier", path))


def test_create_detector_by_type(fake_models):
    assert detector.create_detector(Config(model_type="ssd", model_path="a")) == ("ssd", "a")
    assert detector.create_detector(Config(model_type="classifier", model_path="b")) == ("classifier", "b")


def test_create_detector_wraps_tta(fake_models):
    det = detector.create_detector(Config(model_type="ssd", tta_rotations=(90,)))
    assert isinstance(det, RotationTTA)
    assert det.rotations == [90]


def test_create_detector_unknown_type(fake_models):
    with pytest.raises(ValueError, match="MODEL_TYPE"):
        detector.create_detector(Config(model_type="yolo"))
