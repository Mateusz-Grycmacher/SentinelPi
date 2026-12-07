"""Camera sources. Each reads frames in a background thread and keeps only
the latest one, so slow consumers never see stale, buffered frames."""

import logging
import threading
import time

import cv2

log = logging.getLogger(__name__)


class _ThreadedCamera:
    def __init__(self):
        self._frame = None  # latest frame, RGB
        self._seq = 0
        self._cond = threading.Condition()
        self._running = False
        self._thread = None
        self.error = None
        self.fps = 0.0

    def start(self):
        self._open()
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="camera", daemon=True)
        self._thread.start()
        return self

    def _loop(self):
        count, t0 = 0, time.monotonic()
        while self._running:
            try:
                frame = self._grab()
            except Exception as exc:
                log.exception("Camera read failed")
                self.error = exc
                frame = None
            if frame is None:
                if self.error is None:
                    self.error = RuntimeError("Camera returned no frame")
                with self._cond:
                    self._cond.notify_all()
                return
            with self._cond:
                self._frame = frame
                self._seq += 1
                self._cond.notify_all()
            count += 1
            elapsed = time.monotonic() - t0
            if elapsed >= 1.0:
                self.fps, count, t0 = count / elapsed, 0, time.monotonic()

    def read(self, last_seq=0, timeout=2.0):
        """Wait for a frame newer than `last_seq`. Returns (seq, frame_rgb)."""
        with self._cond:
            ok = self._cond.wait_for(lambda: self._seq != last_seq or self.error is not None, timeout)
            if self.error is not None:
                raise RuntimeError(f"Camera error: {self.error}")
            if not ok:
                raise TimeoutError("No frame from camera")
            return self._seq, self._frame

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._close()

    def _open(self):
        raise NotImplementedError

    def _grab(self):
        raise NotImplementedError

    def _close(self):
        pass


class OpenCVCamera(_ThreadedCamera):
    """USB / V4L2 camera (dev laptop)."""

    def __init__(self, device, width, height):
        super().__init__()
        self.device = int(device) if str(device).isdigit() else device
        self.width, self.height = width, height
        self._cap = None

    def _open(self):
        cap = cv2.VideoCapture(self.device, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open camera {self.device}")
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap
        log.info(
            "OpenCV camera %s: %dx%d @ %.0f fps",
            self.device,
            int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            cap.get(cv2.CAP_PROP_FPS),
        )

    def _grab(self):
        ok, frame = self._cap.read()
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB) if ok else None

    def _close(self):
        if self._cap is not None:
            self._cap.release()


class PiCamera2Camera(_ThreadedCamera):
    """Raspberry Pi CSI camera (Camera Module 3 Wide) via libcamera."""

    def __init__(self, width, height):
        super().__init__()
        self.width, self.height = width, height
        self._cam = None

    def _open(self):
        from picamera2 import Picamera2  # only available in the Pi image

        cam = Picamera2()
        # A sensor mode that covers the full sensor keeps the whole wide FOV;
        # the ISP then scales it down to the requested output size.
        full_mode = max(cam.sensor_modes, key=lambda m: m["size"][0] * m["size"][1])
        config = cam.create_video_configuration(
            # libcamera's "RGB888" is BGR in memory order
            main={"size": (self.width, self.height), "format": "RGB888"},
            raw={"size": full_mode["size"]},
            buffer_count=2,
        )
        cam.configure(config)
        cam.start()
        self._cam = cam
        log.info("Picamera2 started: %dx%d (sensor %s)", self.width, self.height, full_mode["size"])

    def _grab(self):
        return cv2.cvtColor(self._cam.capture_array("main"), cv2.COLOR_BGR2RGB)

    def _close(self):
        if self._cam is not None:
            self._cam.stop()
            self._cam.close()


def create_camera(cfg):
    if cfg.camera_source == "opencv":
        return OpenCVCamera(cfg.camera_device, cfg.camera_width, cfg.camera_height)
    if cfg.camera_source == "picamera2":
        return PiCamera2Camera(cfg.camera_width, cfg.camera_height)
    raise ValueError(f"Unknown CAMERA_SOURCE: {cfg.camera_source}")
