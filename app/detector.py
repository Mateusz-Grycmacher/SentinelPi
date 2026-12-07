"""Person detectors / classifiers running on the Coral Edge TPU.

Every model exposes the same interface: `predict(frame_rgb) -> Result`, where
`person_score` in [0, 1] is what the alarm logic uses and `boxes` are optional
(normalized xmin, ymin, xmax, ymax, score) used only for visualization.
"""

import logging
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from pycoral.adapters import common, detect
from pycoral.utils.edgetpu import list_edge_tpus, make_interpreter

log = logging.getLogger(__name__)


@dataclass
class Result:
    person_score: float
    boxes: list = field(default_factory=list)
    inference_ms: float = 0.0


class _EdgeTpuModel:
    def __init__(self, model_path):
        tpus = list_edge_tpus()
        log.info("Edge TPUs found: %s", tpus)
        if not tpus:
            raise RuntimeError("No Edge TPU found - check USB passthrough (/dev/bus/usb)")

        self.interpreter = make_interpreter(model_path)
        self.interpreter.allocate_tensors()
        self.input_size = common.input_size(self.interpreter)  # (w, h)
        inp = self.interpreter.get_input_details()[0]
        log.info("Model %s, input %s %s", model_path, inp["shape"], inp["dtype"].__name__)
        for out in self.interpreter.get_output_details():
            log.info("  output %s %s %s", out["name"], out["shape"], out["dtype"].__name__)

        # The first invoke uploads the model to the TPU and is much slower.
        t0 = time.perf_counter()
        self.interpreter.invoke()
        log.info("Warm-up invoke: %.1f ms", (time.perf_counter() - t0) * 1000)

    def _set_input(self, frame_rgb):
        resized = cv2.resize(frame_rgb, self.input_size, interpolation=cv2.INTER_AREA)
        common.set_input(self.interpreter, resized)

    def _invoke(self):
        t0 = time.perf_counter()
        self.interpreter.invoke()
        return (time.perf_counter() - t0) * 1000


class SSDPersonDetector(_EdgeTpuModel):
    """COCO SSD detector; person_score = best score of class `person`."""

    PERSON_CLASS_ID = 0  # models/coco_labels.txt: 0 = person

    def __init__(self, model_path, box_threshold=0.3):
        super().__init__(model_path)
        self.box_threshold = box_threshold

    def predict(self, frame_rgb):
        self._set_input(frame_rgb)
        ms = self._invoke()
        w, h = self.input_size
        objs = detect.get_objects(self.interpreter, self.box_threshold)
        boxes = [
            (o.bbox.xmin / w, o.bbox.ymin / h, o.bbox.xmax / w, o.bbox.ymax / h, float(o.score))
            for o in objs
            if o.id == self.PERSON_CLASS_ID
        ]
        score = max((b[4] for b in boxes), default=0.0)
        return Result(person_score=score, boxes=boxes, inference_ms=ms)


class PersonClassifier(_EdgeTpuModel):
    """Binary image classifier (stage 2). Supports a single sigmoid output
    or a 2-class softmax output where `person_index` is the person class."""

    def __init__(self, model_path, person_index=1):
        super().__init__(model_path)
        self.person_index = person_index

    def predict(self, frame_rgb):
        self._set_input(frame_rgb)
        ms = self._invoke()
        out = self.interpreter.get_output_details()[0]
        raw = self.interpreter.get_tensor(out["index"]).astype(np.float32).ravel()
        scale, zero_point = out["quantization"]
        if scale:
            raw = (raw - zero_point) * scale
        score = float(raw[0] if raw.size == 1 else raw[self.person_index])
        return Result(person_score=float(np.clip(score, 0.0, 1.0)), inference_ms=ms)


_ROTATE = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def _unrotate_box(box, angle):
    """Map a normalized box from an image rotated clockwise by `angle` back to the original."""
    x0, y0, x1, y1, score = box
    if angle == 90:
        return (y0, 1 - x1, y1, 1 - x0, score)
    if angle == 180:
        return (1 - x1, 1 - y1, 1 - x0, 1 - y0, score)
    if angle == 270:
        return (1 - y1, x0, 1 - y0, x1, score)
    return box


class RotationTTA:
    """Test-time augmentation: also run the model on rotated copies of the frame.
    COCO detectors are weak on lying / upside-down people; a rotated pass makes
    such a person upright. person_score = max over all passes."""

    def __init__(self, model, rotations):
        self.model = model
        self.rotations = [r for r in rotations if r in _ROTATE]

    def __getattr__(self, name):  # expose input_size, interpreter, ...
        return getattr(self.model, name)

    def predict(self, frame_rgb):
        result = self.model.predict(frame_rgb)
        for angle in self.rotations:
            r = self.model.predict(cv2.rotate(frame_rgb, _ROTATE[angle]))
            result.boxes += [_unrotate_box(b, angle) for b in r.boxes]
            result.person_score = max(result.person_score, r.person_score)
            result.inference_ms += r.inference_ms
        return result


def create_detector(cfg):
    if cfg.model_type == "ssd":
        model = SSDPersonDetector(cfg.model_path)
    elif cfg.model_type == "classifier":
        model = PersonClassifier(cfg.model_path)
    else:
        raise ValueError(f"Unknown MODEL_TYPE: {cfg.model_type}")
    if cfg.tta_rotations:
        log.info("Rotation TTA: %s", cfg.tta_rotations)
        return RotationTTA(model, cfg.tta_rotations)
    return model
