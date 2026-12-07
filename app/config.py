"""Runtime configuration read from environment variables."""

import os
from dataclasses import dataclass


def _env(name, default, cast=str):
    value = os.environ.get(name)
    return default if value in (None, "") else cast(value)


def _int_tuple(value):
    return tuple(int(v) for v in value.replace(" ", "").split(",") if v)


@dataclass(frozen=True)
class Config:
    camera_source: str = "opencv"  # opencv | picamera2
    camera_device: str = "/dev/video0"
    camera_width: int = 1280
    camera_height: int = 720

    model_path: str = "/app/models/ssdlite_mobiledet_coco_qat_postprocess_edgetpu.tflite"
    model_type: str = "ssd"  # ssd | classifier
    threshold: float = 0.5
    tta_rotations: tuple = ()  # e.g. (90,) or (90, 270)

    alarm_frames: int = 3  # consecutive "person" frames to raise alarm
    clear_frames: int = 10  # consecutive "no person" frames to clear it
    clear_margin: float = 0.1  # hysteresis below threshold

    stream_port: int = 8080
    jpeg_quality: int = 80

    @classmethod
    def from_env(cls):
        return cls(
            camera_source=_env("CAMERA_SOURCE", cls.camera_source).lower(),
            camera_device=_env("CAMERA_DEVICE", cls.camera_device),
            camera_width=_env("CAMERA_WIDTH", cls.camera_width, int),
            camera_height=_env("CAMERA_HEIGHT", cls.camera_height, int),
            model_path=_env("MODEL_PATH", cls.model_path),
            model_type=_env("MODEL_TYPE", cls.model_type).lower(),
            threshold=_env("THRESHOLD", cls.threshold, float),
            tta_rotations=_env("TTA_ROTATIONS", cls.tta_rotations, _int_tuple),
            alarm_frames=_env("ALARM_FRAMES", cls.alarm_frames, int),
            clear_frames=_env("CLEAR_FRAMES", cls.clear_frames, int),
            clear_margin=_env("CLEAR_MARGIN", cls.clear_margin, float),
            stream_port=_env("STREAM_PORT", cls.stream_port, int),
            jpeg_quality=_env("JPEG_QUALITY", cls.jpeg_quality, int),
        )
