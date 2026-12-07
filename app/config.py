"""Runtime configuration read from environment variables."""

import logging
import os
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


def _env(name, default, cast=str):
    value = os.environ.get(name)
    return default if value in (None, "") else cast(value)


def _int_tuple(value):
    return tuple(int(v) for v in value.replace(" ", "").split(",") if v)


def _phone_numbers(value):
    """Valid numbers, deduplicated; a malformed entry is skipped (with a warning), not fatal."""
    numbers = []
    for raw in re.split(r"[,;]", value):
        number = re.sub(r"[\s()-]", "", raw)
        if not number:
            continue
        if not re.fullmatch(r"\+?[0-9]{6,15}", number):
            log.warning("SMS_NUMBERS: %r is not a phone number - skipped", raw.strip())
            continue
        numbers.append(number)
    return tuple(dict.fromkeys(numbers))


def _chat_ids(value):
    """Telegram chat ids (negative for groups); a malformed entry is skipped with a warning."""
    ids = []
    for raw in re.split(r"[,;\s]+", value):
        if not raw:
            continue
        if not re.fullmatch(r"-?[0-9]{1,20}", raw):
            log.warning("TELEGRAM_CHAT_IDS: %r is not a chat id - skipped", raw)
            continue
        ids.append(int(raw))
    return tuple(dict.fromkeys(ids))


def _names(value):
    """Comma/space separated lowercase names; "none" = empty list."""
    names = tuple(n for n in re.split(r"[,;\s]+", value.strip().lower()) if n)
    return () if names == ("none",) else names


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

    # Motion detection (structure-based, ignores lighting changes): a second, separate alarm
    motion: bool = True
    motion_width: int = 320  # analysis width in pixels
    motion_threshold: float = 0.5  # local correlation with the background below this = changed
    motion_texture: float = 5.0  # grey-level contrast a region needs to be compared at all
    motion_min_area: float = 0.005  # smallest moving region, fraction of the frame (0.5 %)
    motion_max_area: float = 0.5  # more at once = global lighting change, ignored
    motion_learn: float = 0.05  # background learning rate per frame
    motion_frames: int = 3  # consecutive motion frames to raise the motion alarm (a flash is 1-2)
    motion_clear_frames: int = 10
    motion_record: bool = True  # motion while armed also records a clip
    motion_channels: tuple = ("mail", "telegram", "ntfy")  # alert channels for motion (SMS only for a person)
    motion_alert_text: str = "SentinelPi: wykryto ruch {time}"
    motion_mail_subject: str = "SentinelPi: ruch {time}"
    motion_ntfy_title: str = "SentinelPi: ruch"
    motion_ntfy_priority: int = 4  # high, below the urgent person alarm
    motion_alert_cooldown: float = 600.0
    motion_alert_max_per_day: int = 20

    stream_port: int = 8080
    jpeg_quality: int = 80

    # Arming from the web panel (needs PANEL_PIN; without it the system is always armed)
    panel_pin: str = field(default="", repr=False)
    panel_session_days: float = 30.0  # stay logged in on the phone this long
    exit_delay: float = 30.0  # seconds to leave and lock the door after "arm"
    entry_delay: float = 0.0  # seconds to disarm after a detection before the alert goes out (0 = at once)
    state_dir: str = "/app/state"  # arming state survives restarts and power cuts

    record: bool = True  # save intrusion clips
    record_dir: str = "/app/recordings"
    record_fps: float = 5.0
    record_width: int = 960
    record_crf: int = 28  # H.264 quality, higher = smaller file
    pre_roll: float = 5.0  # seconds before the first detection
    post_roll: float = 10.0  # seconds after the last detection
    max_clip: float = 30.0  # longer intrusions are split into parts of this length
    keep_uploaded_mb: int = 1000  # local copies of uploaded files kept up to this size

    upload_url: str = field(default="", repr=False)  # Apps Script web app /exec URL (keep private)
    upload_secret: str = field(default="", repr=False)
    upload_timeout: float = 120.0

    # Intrusion alerts: channels in this order; missing configuration only skips a channel
    notify_channels: tuple = ("sms", "mail", "telegram", "ntfy")
    alert_text: str = "SentinelPi: ALARM - wykryto osobę {time}"  # SMS drops the Polish letters itself
    alert_image: bool = True  # snapshot for mail / Telegram (ntfy only with NTFY_IMAGE=1)
    alert_cooldown: float = 600.0  # no new alert within this many seconds of the last one
    alert_max_per_day: int = 10  # alerts per day (one alert = one message per recipient and channel)
    alert_retry_for: float = 1800.0  # a failed delivery is retried for this long

    # SMS alerts through a Teltonika router (RutOS REST API)
    sms_numbers: tuple = field(default=(), repr=False)  # e.g. ("+48600100200", "+48600300400")
    sms_router_url: str = ""  # e.g. https://192.168.1.1
    sms_user: str = ""
    sms_password: str = field(default="", repr=False)
    sms_modem: str = ""  # e.g. "2-1"; empty = router's primary modem
    sms_tls_verify: bool = True
    sms_tls_fingerprint: str = ""  # SHA-256 of the router certificate (pinning)
    sms_timeout: float = 15.0

    # E-mail alerts through the Apps Script (UPLOAD_URL / UPLOAD_SECRET); recipients = script's MAIL_TO
    mail_subject: str = "SentinelPi: ALARM {time}"
    mail_timeout: float = 60.0

    # Telegram alerts through a bot
    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_ids: tuple = field(default=(), repr=False)
    telegram_api_url: str = "https://api.telegram.org"
    telegram_timeout: float = 30.0

    # ntfy push notifications (public ntfy.sh or self-hosted)
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = field(default="", repr=False)  # long random name, anyone who knows it can read it
    ntfy_token: str = field(default="", repr=False)  # access token for protected topics / own server
    ntfy_priority: int = 5  # 1-5, 5 = urgent (long vibration, pop-over)
    ntfy_title: str = "SentinelPi: ALARM"
    ntfy_image: bool = False  # text only; the snapshot goes by e-mail, not to a public server
    ntfy_timeout: float = 30.0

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
            motion=_env("MOTION", cls.motion, _bool),
            motion_width=_env("MOTION_WIDTH", cls.motion_width, int),
            motion_threshold=_env("MOTION_THRESHOLD", cls.motion_threshold, float),
            motion_texture=_env("MOTION_TEXTURE", cls.motion_texture, float),
            motion_min_area=_env("MOTION_MIN_AREA", cls.motion_min_area, float),
            motion_max_area=_env("MOTION_MAX_AREA", cls.motion_max_area, float),
            motion_learn=_env("MOTION_LEARN", cls.motion_learn, float),
            motion_frames=_env("MOTION_FRAMES", cls.motion_frames, int),
            motion_clear_frames=_env("MOTION_CLEAR_FRAMES", cls.motion_clear_frames, int),
            motion_record=_env("MOTION_RECORD", cls.motion_record, _bool),
            motion_channels=_env("MOTION_CHANNELS", cls.motion_channels, _names),
            motion_alert_text=_env("MOTION_ALERT_TEXT", cls.motion_alert_text),
            motion_mail_subject=_env("MOTION_MAIL_SUBJECT", cls.motion_mail_subject),
            motion_ntfy_title=_env("MOTION_NTFY_TITLE", cls.motion_ntfy_title),
            motion_ntfy_priority=_env("MOTION_NTFY_PRIORITY", cls.motion_ntfy_priority, int),
            motion_alert_cooldown=_env("MOTION_ALERT_COOLDOWN", cls.motion_alert_cooldown, float),
            motion_alert_max_per_day=_env("MOTION_ALERT_MAX_PER_DAY", cls.motion_alert_max_per_day, int),
            stream_port=_env("STREAM_PORT", cls.stream_port, int),
            jpeg_quality=_env("JPEG_QUALITY", cls.jpeg_quality, int),
            panel_pin=_env("PANEL_PIN", cls.panel_pin).strip(),
            panel_session_days=_env("PANEL_SESSION_DAYS", cls.panel_session_days, float),
            exit_delay=_env("EXIT_DELAY", cls.exit_delay, float),
            entry_delay=_env("ENTRY_DELAY", cls.entry_delay, float),
            state_dir=_env("STATE_DIR", cls.state_dir),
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
            notify_channels=_env("NOTIFY_CHANNELS", cls.notify_channels, _names),
            alert_text=_env("ALERT_TEXT", cls.alert_text),
            alert_image=_env("ALERT_IMAGE", cls.alert_image, _bool),
            alert_cooldown=_env("ALERT_COOLDOWN", cls.alert_cooldown, float),
            alert_max_per_day=_env("ALERT_MAX_PER_DAY", cls.alert_max_per_day, int),
            alert_retry_for=_env("ALERT_RETRY_FOR", cls.alert_retry_for, float),
            sms_numbers=_env("SMS_NUMBERS", cls.sms_numbers, _phone_numbers),
            sms_router_url=_env("SMS_ROUTER_URL", cls.sms_router_url),
            sms_user=_env("SMS_USER", cls.sms_user),
            sms_password=_env("SMS_PASSWORD", cls.sms_password),
            sms_modem=_env("SMS_MODEM", cls.sms_modem),
            sms_tls_verify=_env("SMS_TLS_VERIFY", cls.sms_tls_verify, _bool),
            sms_tls_fingerprint=_env("SMS_TLS_FINGERPRINT", cls.sms_tls_fingerprint),
            sms_timeout=_env("SMS_TIMEOUT", cls.sms_timeout, float),
            mail_subject=_env("MAIL_SUBJECT", cls.mail_subject),
            mail_timeout=_env("MAIL_TIMEOUT", cls.mail_timeout, float),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN", cls.telegram_bot_token).strip(),
            telegram_chat_ids=_env("TELEGRAM_CHAT_IDS", cls.telegram_chat_ids, _chat_ids),
            telegram_api_url=_env("TELEGRAM_API_URL", cls.telegram_api_url),
            telegram_timeout=_env("TELEGRAM_TIMEOUT", cls.telegram_timeout, float),
            ntfy_url=_env("NTFY_URL", cls.ntfy_url),
            ntfy_topic=_env("NTFY_TOPIC", cls.ntfy_topic).strip(),
            ntfy_token=_env("NTFY_TOKEN", cls.ntfy_token).strip(),
            ntfy_priority=_env("NTFY_PRIORITY", cls.ntfy_priority, int),
            ntfy_title=_env("NTFY_TITLE", cls.ntfy_title),
            ntfy_image=_env("NTFY_IMAGE", cls.ntfy_image, _bool),
            ntfy_timeout=_env("NTFY_TIMEOUT", cls.ntfy_timeout, float),
        )
