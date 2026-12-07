"""SentinelPi main loop: camera -> Edge TPU model -> alarm -> outputs."""

import logging
import signal
import time

import cv2

from . import overlay
from .alarm import INTRUSION, Alarm
from .camera import create_camera
from .config import Config
from .detector import create_detector
from .notifier import create_notifier
from .outputs import MjpegServer
from .recorder import Recorder, snapshot_jpeg
from .uploader import Uploader

log = logging.getLogger("sentinelpi")


class RateMeter:
    def __init__(self):
        self.count, self.start, self.value = 0, time.monotonic(), 0.0

    def tick(self):
        self.count += 1
        elapsed = time.monotonic() - self.start
        if elapsed >= 1.0:
            self.value = self.count / elapsed
            self.count, self.start = 0, time.monotonic()


def _snapshot(frame_bgr, boxes):
    try:
        return snapshot_jpeg(frame_bgr, boxes, time.time(), width=1280)
    except Exception:  # an alert without a picture is still an alert
        log.exception("Alert snapshot failed")
        return None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.from_env()
    log.info("Config: %s", cfg)

    stop = False

    def _on_signal(signum, _frame):
        nonlocal stop
        log.info("Received signal %d, stopping", signum)
        stop = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    detector = create_detector(cfg)
    alarm = Alarm(cfg.threshold, cfg.alarm_frames, cfg.clear_frames, cfg.clear_margin)
    uploader = Uploader(cfg.record_dir, cfg.upload_url, cfg.upload_secret, cfg.upload_timeout, cfg.keep_uploaded_mb)
    recorder = None
    if cfg.record:
        recorder = Recorder(
            cfg.record_dir,
            fps=cfg.record_fps,
            width=cfg.record_width,
            pre_roll=cfg.pre_roll,
            post_roll=cfg.post_roll,
            max_clip=cfg.max_clip,
            crf=cfg.record_crf,
            on_file=uploader.notify,
        )
    uploader.start()
    notifier = create_notifier(cfg).start()
    stream = MjpegServer(cfg.stream_port, cfg.jpeg_quality).start()
    camera = create_camera(cfg).start()

    meter = RateMeter()
    seq = 0
    try:
        while not stop:
            # The camera thread keeps only the newest frame, so every loop
            # iteration processes a fresh frame and the loop runs at
            # min(camera fps, inference fps).
            seq, frame_rgb = camera.read(seq)
            result = detector.predict(frame_rgb)
            meter.tick()

            frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
            if alarm.update(result.person_score) == INTRUSION:
                notifier.intrusion(image=_snapshot(frame_bgr, result.boxes) if cfg.alert_image else None)
            if recorder:
                # Clean frame (only boxes + timestamp), before the preview overlay is drawn on it.
                detected = result.person_score >= cfg.threshold
                recorder.push(frame_bgr, result.boxes, detected, alarm.state == INTRUSION)
            overlay.draw(
                frame_bgr,
                result,
                alarm,
                cfg.threshold,
                camera.fps,
                meter.value,
                recording=bool(recorder and recorder.recording),
                pending=uploader.pending,
            )

            stream.publish(frame_bgr)
    finally:
        camera.stop()
        if recorder:
            recorder.close()
        uploader.stop()
        notifier.stop()
        stream.close()
        log.info("Stopped")


if __name__ == "__main__":
    main()
