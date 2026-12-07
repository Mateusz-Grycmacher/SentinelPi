import pytest

from app.config import Config

ENV_NAMES = [
    "CAMERA_SOURCE", "CAMERA_DEVICE", "MODEL_TYPE", "THRESHOLD", "TTA_ROTATIONS", "ALARM_FRAMES",
    "RECORD", "RECORD_FPS", "PRE_ROLL", "UPLOAD_URL", "UPLOAD_SECRET", "UPLOAD_TIMEOUT",
]  # fmt: skip


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_without_env():
    assert Config.from_env() == Config()


def test_values_are_parsed_and_cast(monkeypatch):
    monkeypatch.setenv("CAMERA_SOURCE", "PiCamera2")
    monkeypatch.setenv("MODEL_TYPE", "Classifier")
    monkeypatch.setenv("THRESHOLD", "0.65")
    monkeypatch.setenv("ALARM_FRAMES", "5")
    monkeypatch.setenv("TTA_ROTATIONS", " 90, 270 ,")
    monkeypatch.setenv("RECORD_FPS", "2.5")
    monkeypatch.setenv("UPLOAD_TIMEOUT", "30")
    cfg = Config.from_env()
    assert cfg.camera_source == "picamera2"
    assert cfg.model_type == "classifier"
    assert cfg.threshold == 0.65
    assert cfg.alarm_frames == 5
    assert cfg.tta_rotations == (90, 270)
    assert cfg.record_fps == 2.5
    assert cfg.upload_timeout == 30.0


def test_empty_value_means_default(monkeypatch):
    monkeypatch.setenv("THRESHOLD", "")
    monkeypatch.setenv("CAMERA_DEVICE", "")
    cfg = Config.from_env()
    assert cfg.threshold == Config.threshold
    assert cfg.camera_device == Config.camera_device


@pytest.mark.parametrize(
    "value, expected",
    [("1", True), ("true", True), ("YES", True), (" on ", True), ("0", False), ("false", False), ("no", False)],
)
def test_record_flag(monkeypatch, value, expected):
    monkeypatch.setenv("RECORD", value)
    assert Config.from_env().record is expected


def test_invalid_number_raises(monkeypatch):
    monkeypatch.setenv("ALARM_FRAMES", "three")
    with pytest.raises(ValueError):
        Config.from_env()


def test_secret_not_in_repr(monkeypatch):
    monkeypatch.setenv("UPLOAD_SECRET", "do-not-print-me")
    cfg = Config.from_env()
    assert cfg.upload_secret == "do-not-print-me"
    assert "do-not-print-me" not in repr(cfg)
