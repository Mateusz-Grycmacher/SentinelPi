"""Runtime configuration read from environment variables."""

import os
import re
from dataclasses import dataclass, field


def _env(name, default, cast=str):
    value = os.environ.get(name)
    return default if value in (None, "") else cast(value)


def _int_tuple(value):
    return tuple(int(v) for v in value.replace(" ", "").split(",") if v)


def _phone_numbers(value):
    numbers = []
    for raw in re.split(r"[,;]", value):
        number = re.sub(r"[\s()-]", "", raw)
        if not number:
            continue
        if not re.fullmatch(r"\+?[0-9]{6,15}", number):
            raise ValueError(f"Bad phone number in SMS_NUMBERS: {raw.strip()!r}")
        numbers.append(number)
    return tuple(dict.fromkeys(numbers))


def _bool(value):
    return value.strip().lower() in ("1", "true", "yes", "on")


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

    record: bool = True  # save intrusion clips
    record_dir: str = "/app/recordings"
    record_fps: float = 5.0
    record_width: int = 960
    record_crf: int = 28  # H.264 quality, higher = smaller file
    pre_roll: float = 5.0  # seconds before the first detection
    post_roll: float = 10.0  # seconds after the last detection
    max_clip: float = 30.0  # longer intrusions are split into parts of this length
    keep_uploaded_mb: int = 1000  # local copies of uploaded files kept up to this size

    upload_url: str = ""  # Apps Script web app /exec URL
    upload_secret: str = field(default="", repr=False)
    upload_timeout: float = 120.0

    # SMS alerts through a Teltonika router (RutOS REST API)
    sms_numbers: tuple = field(default=(), repr=False)  # e.g. ("+48600100200", "+48600300400")
    sms_router_url: str = ""  # e.g. https://192.168.1.1
    sms_user: str = ""
    sms_password: str = field(default="", repr=False)
    sms_modem: str = ""  # e.g. "2-1"; empty = router's primary modem
    sms_tls_verify: bool = True
    sms_tls_fingerprint: str = ""  # SHA-256 of the router certificate (pinning)
    sms_text: str = "SentinelPi: ALARM - wykryto osobe {time}"
    sms_cooldown: float = 600.0  # no new alert within this many seconds of the last one
    sms_max_per_day: int = 10  # alerts per day (each alert = one SMS per number)
    sms_timeout: float = 15.0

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
            record=_env("RECORD", cls.record, _bool),
            record_dir=_env("RECORD_DIR", cls.record_dir),
            record_fps=_env("RECORD_FPS", cls.record_fps, float),
            record_width=_env("RECORD_WIDTH", cls.record_width, int),
            record_crf=_env("RECORD_CRF", cls.record_crf, int),
            pre_roll=_env("PRE_ROLL", cls.pre_roll, float),
            post_roll=_env("POST_ROLL", cls.post_roll, float),
            max_clip=_env("MAX_CLIP", cls.max_clip, float),
            keep_uploaded_mb=_env("KEEP_UPLOADED_MB", cls.keep_uploaded_mb, int),
            upload_url=_env("UPLOAD_URL", cls.upload_url),
            upload_secret=_env("UPLOAD_SECRET", cls.upload_secret),
            upload_timeout=_env("UPLOAD_TIMEOUT", cls.upload_timeout, float),
            sms_numbers=_env("SMS_NUMBERS", cls.sms_numbers, _phone_numbers),
            sms_router_url=_env("SMS_ROUTER_URL", cls.sms_router_url),
            sms_user=_env("SMS_USER", cls.sms_user),
            sms_password=_env("SMS_PASSWORD", cls.sms_password),
            sms_modem=_env("SMS_MODEM", cls.sms_modem),
            sms_tls_verify=_env("SMS_TLS_VERIFY", cls.sms_tls_verify, _bool),
            sms_tls_fingerprint=_env("SMS_TLS_FINGERPRINT", cls.sms_tls_fingerprint),
            sms_text=_env("SMS_TEXT", cls.sms_text),
            sms_cooldown=_env("SMS_COOLDOWN", cls.sms_cooldown, float),
            sms_max_per_day=_env("SMS_MAX_PER_DAY", cls.sms_max_per_day, int),
            sms_timeout=_env("SMS_TIMEOUT", cls.sms_timeout, float),
        )
