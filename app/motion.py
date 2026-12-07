"""Motion detection that ignores lighting changes.

Plain frame differencing fires on every flash, headlight beam, cloud or camera exposure change.
Here frames are compared by their *structure*, with the local normalised cross-correlation (NCC)
between the frame and a slowly learnt background, in small windows around every pixel:

- NCC does not change when the brightness of a window is scaled or shifted (I' = a*I + b), so a
  lamp, a cloud, a beam of light or an exposure step is not motion; a new object changes the
  pattern inside the window and the correlation drops;
- only windows with texture in the current frame count (flat ones carry no pattern, and a
  region that only got darker loses its texture rather than gaining a new one); a person in
  front of a flat wall is textured where the wall is not, so it counts;
- windows with saturated pixels (a flash, headlights straight into the lens) are skipped;
- regions below ``min_area`` of the frame are noise; a change over ``max_area`` at once, or a
  step in the mean brightness of more than x1.4, is a global change (light switched on or off,
  camera exposure), the background is reset and the frame is ignored;
- the alarm itself (app/alarm.py) needs several consecutive motion frames, so a single-frame
  flash never raises it.

Comparing against a background (instead of only the previous frame) also catches slow movement.
Something that moved and stays still is learnt into the background within a few seconds.
Known limit: the sharp edge of a moving shadow (e.g. a window frame lit by passing headlights)
is a real change of pattern and can still look like motion.
"""

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np

log = logging.getLogger(__name__)

SATURATED = 240  # grey level treated as clipped: no pattern left to compare
MAX_GAIN = 3.0  # strongest brightness change (x3) still treated as lighting in flat areas
GLOBAL_STEP = 1.4  # mean brightness changed more than this (either way): lighting / exposure step


@dataclass
class MotionResult:
    moving: bool = False
    area: float = 0.0  # fraction of the frame in motion regions
    boxes: list = field(default_factory=list)  # (xmin, ymin, xmax, ymax, area), normalised
    lighting: bool = False  # frame skipped as a global lighting change


class MotionDetector:
    def __init__(
        self, width=320, threshold=0.5, min_area=0.005, max_area=0.5, learn=0.05, window=9, texture=5.0, warmup=10
    ):
        self.width = width
        self.threshold = threshold  # NCC below this = changed pattern
        self.min_area = min_area
        self.max_area = max_area
        self.learn = learn
        self.window = (window, window)
        self.min_var = texture**2  # grey-level std dev a window needs to count as textured
        self.warmup = warmup
        self._background = None
        self._frames = 0
        self._open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        self._close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))

    def reset(self):
        self._background, self._frames = None, 0

    def _grey(self, frame_rgb):
        h, w = frame_rgb.shape[:2]
        size = (self.width, max(1, round(h * self.width / w)))
        small = cv2.resize(frame_rgb, size, interpolation=cv2.INTER_AREA)
        grey = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
        return cv2.GaussianBlur(grey, (3, 3), 0)

    def _box(self, img):
        return cv2.boxFilter(img, -1, self.window, normalize=True, borderType=cv2.BORDER_REFLECT)

    def changed_mask(self, grey, background):
        """1 where the local pattern differs from the background."""
        mu_a, mu_b = self._box(grey), self._box(background)
        var_a = np.maximum(self._box(grey * grey) - mu_a * mu_a, 0)
        var_b = np.maximum(self._box(background * background) - mu_b * mu_b, 0)
        cov = self._box(grey * background) - mu_a * mu_b
        textured = var_a > self.min_var
        # Background flat (no pattern to correlate with): a window there is new only if its
        # contrast grew more than any lighting change would scale it (more than MAX_GAIN times).
        flat_bg = var_b <= self.min_var
        new = var_a > MAX_GAIN**2 * var_b
        ncc = cov / np.sqrt(var_a * var_b + 1e-6)
        saturated = self._box(((grey >= SATURATED) | (background >= SATURATED)).astype(np.float32)) > 0
        changed = textured & ((flat_bg & new) | (~flat_bg & (ncc < self.threshold))) & ~saturated
        return changed.astype(np.uint8)

    def update(self, frame_rgb):
        grey = self._grey(frame_rgb)
        if self._background is None or self._background.shape != grey.shape:
            self._background, self._frames = grey.copy(), 1
            return MotionResult()
        self._frames += 1
        if self._frames <= self.warmup:  # let the background settle (camera auto exposure)
            cv2.accumulateWeighted(grey, self._background, 0.5)
            return MotionResult()

        ratio = (float(grey.mean()) + 1.0) / (float(self._background.mean()) + 1.0)
        if not 1 / GLOBAL_STEP < ratio < GLOBAL_STEP:
            self._background = grey.copy()
            log.info("Brightness step x%.2f ignored (lighting / exposure)", ratio)
            return MotionResult(lighting=True)

        mask = self.changed_mask(grey, self._background)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._open)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._close)
        changed = float(mask.mean())
        if changed > self.max_area:
            self._background = grey.copy()
            log.info("Global change of %.0f%% of the frame ignored (lighting / exposure)", changed * 100)
            return MotionResult(lighting=True)

        h, w = mask.shape
        count, _labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        boxes, area = [], 0.0
        for x, y, bw, bh, pixels in stats[1:count]:
            fraction = pixels / (w * h)
            if fraction >= self.min_area:
                boxes.append((x / w, y / h, (x + bw) / w, (y + bh) / h, fraction))
                area += fraction
        cv2.accumulateWeighted(grey, self._background, self.learn)
        return MotionResult(moving=bool(boxes), area=area, boxes=boxes)
