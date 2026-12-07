"""Intrusion clip recording: pre-roll ring buffer, post-roll, low-fps H.264 segments.

Frames are sampled at a constant ``fps`` (dropped or duplicated as needed), downscaled,
stamped with the wall-clock time and kept as JPEG in a ring buffer covering ``pre_roll``
seconds. When the alarm is on (person, or motion) and it is detected, a clip starts with the buffered
frames from ``pre_roll`` seconds before the first detection and lasts until ``post_roll``
seconds after the last one. Long intrusions are split into ``max_clip`` second parts, so
evidence leaves the device while the intrusion is still going on.

Clips are fragmented MP4, so a clip cut short by a power loss is still playable; such
leftovers are moved to the outbox on the next start.
"""

import logging
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2

log = logging.getLogger(__name__)

RED = (0, 0, 255)
WHITE = (255, 255, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX
PART_SUFFIX = ".part"


def snapshot_jpeg(frame_bgr, boxes, t, width=960):
    """JPEG of a clean frame scaled to ``width``, with the detection boxes and the time drawn on it."""
    h, w = frame_bgr.shape[:2]
    scale = min(1.0, width / w)
    img = cv2.resize(frame_bgr, (round(w * scale) // 2 * 2, round(h * scale) // 2 * 2), interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    for xmin, ymin, xmax, ymax, _score in boxes:
        cv2.rectangle(img, (int(xmin * w), int(ymin * h)), (int(xmax * w), int(ymax * h)), RED, 2)
    stamp = datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")
    cv2.putText(img, stamp, (10, h - 12), FONT, 0.6, (0, 0, 0), 4)
    cv2.putText(img, stamp, (10, h - 12), FONT, 0.6, WHITE, 1)
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def recording_dirs(root):
    root = Path(root)
    dirs = {name: root / name for name in ("tmp", "outbox", "uploaded", "failed")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


class ClipWriter:
    """Pipes JPEG frames to ffmpeg in a background thread; never blocks the caller."""

    def __init__(self, path, final_path, fps, crf, on_done=None):
        self.path, self.final_path, self.on_done = Path(path), Path(final_path), on_done
        self.frames = 0
        self._queue = queue.Queue(maxsize=int(fps * 30))
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-g", str(max(1, int(fps * 2))),
            "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", str(self.path),
        ]  # fmt: skip
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        self._thread = threading.Thread(target=self._run, name=f"clip-{self.path.stem}", daemon=True)
        self._thread.start()

    def write(self, jpeg, count=1):
        for _ in range(count):
            try:
                self._queue.put_nowait(jpeg)
                self.frames += 1
            except queue.Full:
                log.warning("Clip writer is lagging, dropping a frame")
                return

    def close(self):
        """Finish the clip asynchronously (ffmpeg flush + move to the outbox)."""
        self._queue.put(None)

    def join(self, timeout=None):
        self._thread.join(timeout)

    def _run(self):
        broken = False
        while (jpeg := self._queue.get()) is not None:
            if broken:
                continue
            try:
                self._proc.stdin.write(jpeg)
            except (BrokenPipeError, OSError):
                broken = True
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        err = self._proc.stderr.read().decode(errors="replace").strip()
        code = self._proc.wait()
        if code != 0 or not self.path.exists():
            log.error("ffmpeg failed for %s (exit %s): %s", self.path.name, code, err)
            self.path.unlink(missing_ok=True)
            return
        self.path.rename(self.final_path)
        log.info("Clip ready: %s (%.0f kB)", self.final_path.name, self.final_path.stat().st_size / 1024)
        if self.on_done:
            self.on_done()


class Recorder:
    def __init__(self, root, fps=5.0, width=960, pre_roll=5.0, post_roll=10.0, max_clip=30.0, crf=28, on_file=None):
        self.fps, self.width, self.crf = fps, width, crf
        self.pre_roll, self.post_roll, self.max_clip = pre_roll, post_roll, max_clip
        self.on_file = on_file or (lambda: None)
        self.dirs = recording_dirs(root)
        self.recording = False
        self._buffer = deque()  # (t, jpeg, count)
        self._next_tick = 0.0
        self._streak_start = None
        self._last_detection = 0.0
        self._event = None
        self._part = 0
        self._segment_start = 0.0
        self._writer = None
        self._writers = []
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg not found - recording needs it")
        self._recover_leftovers()

    def _recover_leftovers(self):
        for part in self.dirs["tmp"].glob(f"*{PART_SUFFIX}"):
            if part.stat().st_size > 4096:  # more than just the MP4 header
                target = self.dirs["outbox"] / part.name.removesuffix(PART_SUFFIX)
                part.rename(target)
                log.warning("Recovered unfinished clip %s", target.name)
            else:
                part.unlink()

    def push(self, frame_bgr, boxes, detected, alarm_active, now=None):
        """Feed every processed frame (clean, before the preview overlay is drawn)."""
        t = time.time() if now is None else now

        if detected:
            self._last_detection = t
            if self._streak_start is None:
                self._streak_start = t
        elif not self.recording:
            self._streak_start = None

        # Constant-rate sampling: skip frames between ticks, repeat a frame if the loop lagged.
        period = 1.0 / self.fps
        if self._next_tick and t < self._next_tick:
            return
        if not self._next_tick or t - self._next_tick > 2.0:  # first frame or long stall: no copies
            count, self._next_tick = 1, t + period
        else:
            count = 1 + int((t - self._next_tick) / period)
            self._next_tick += count * period
        jpeg = self._encode(frame_bgr, boxes, t)

        self._buffer.append((t, jpeg, count))
        while self._buffer and self._buffer[0][0] < t - self.pre_roll - 5.0:
            self._buffer.popleft()

        if not self.recording and alarm_active and detected:
            self._start(t, jpeg)
        elif self.recording:
            self._writer.write(jpeg, count)
            if t - self._last_detection >= self.post_roll:
                self._finish_segment()
                self.recording = False
                self._streak_start = None
                log.info("Recording of %s finished (%d parts)", self._event, self._part)
            elif t - self._segment_start >= self.max_clip:
                self._finish_segment()
                self._open_segment(t)

    def pause(self):
        """System not armed: end a running clip at once and drop the pre-roll buffer, so nothing
        from the disarmed time (or the exit delay) is kept or uploaded."""
        if self.recording:
            self._finish_segment()
            self.recording = False
            log.info("Recording of %s stopped: system not armed (%d parts)", self._event, self._part)
        self._buffer.clear()
        self._next_tick = 0.0
        self._streak_start = None

    def _encode(self, frame_bgr, boxes, t):
        return snapshot_jpeg(frame_bgr, boxes, t, self.width)

    def _start(self, t, jpeg):
        self.recording = True
        self._event = datetime.fromtimestamp(t).strftime("%Y%m%d-%H%M%S")
        self._part = 0
        log.warning("Intrusion recording started: %s", self._event)
        self._write_atomic(f"{self._event}_alarm.jpg", jpeg)

        first = self._streak_start if self._streak_start is not None else t
        self._open_segment(t)
        for bt, bjpeg, bcount in self._buffer:
            if bt >= first - self.pre_roll:
                self._segment_start = min(self._segment_start, bt)  # pre-roll counts into max_clip
                self._writer.write(bjpeg, bcount)

    def _open_segment(self, t):
        self._part += 1
        name = f"{self._event}_p{self._part:02d}.mp4"
        self._segment_start = t
        self._writer = ClipWriter(
            self.dirs["tmp"] / (name + PART_SUFFIX), self.dirs["outbox"] / name, self.fps, self.crf, self.on_file
        )
        self._writers.append(self._writer)

    def _finish_segment(self):
        if self._writer:
            self._writer.close()
            self._writer = None
        self._writers = [w for w in self._writers if w._thread.is_alive()]

    def _write_atomic(self, name, data):
        tmp = self.dirs["tmp"] / (name + ".tmp")
        tmp.write_bytes(data)
        tmp.rename(self.dirs["outbox"] / name)
        self.on_file()

    def close(self):
        if self.recording:
            self._finish_segment()
            self.recording = False
        for w in self._writers:
            w.join(timeout=30)
