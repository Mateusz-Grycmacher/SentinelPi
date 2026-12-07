"""Intrusion state machine with hysteresis to suppress single-frame flicker."""

import logging
import time

log = logging.getLogger(__name__)

CLEAR = "CLEAR"
INTRUSION = "INTRUSION"


class Alarm:
    def __init__(self, threshold, alarm_frames, clear_frames, clear_margin):
        self.on_threshold = threshold
        self.off_threshold = max(0.0, threshold - clear_margin)
        self.alarm_frames = alarm_frames
        self.clear_frames = clear_frames
        self.state = CLEAR
        self.since = time.time()
        self._hits = 0
        self._misses = 0

    def update(self, person_score):
        """Feed one score; returns the new state if it changed, else None."""
        if self.state == CLEAR:
            self._hits = self._hits + 1 if person_score >= self.on_threshold else 0
            if self._hits >= self.alarm_frames:
                return self._set(INTRUSION, person_score)
        else:
            self._misses = self._misses + 1 if person_score < self.off_threshold else 0
            if self._misses >= self.clear_frames:
                return self._set(CLEAR, person_score)
        return None

    def _set(self, state, score):
        self.state, self.since = state, time.time()
        self._hits = self._misses = 0
        log.warning("Alarm state -> %s (score %.2f)", state, score)
        # TODO: hooks for SMS notification / video upload
        return state
