import logging
import threading

import pytest

from app import notifier as notifier_module
from app.alerts.base import Channel, ChannelError, format_text
from app.config import Config, _chat_ids, _names
from app.notifier import Notifier, build_channels, create_motion_notifier, create_notifier

TOKEN = "123456789:" + "A" * 35
SMS = {"sms_numbers": ("+48600100200",), "sms_router_url": "https://192.168.1.1", "sms_user": "u", "sms_password": "p"}
MAIL = {"upload_url": "https://script.google.com/macros/s/x/exec", "upload_secret": "s"}
TELEGRAM = {"telegram_bot_token": TOKEN, "telegram_chat_ids": (111,)}
NTFY = {"ntfy_topic": "sentinelpi-abcdefghijklmnopqrstuvwx"}


class FakeChannel(Channel):
    def __init__(self, name, targets=(None,), errors=()):
        self.name, self._targets = name, tuple(targets)
        self.errors = list(errors)  # raised by the next sends, in order
        self.sent = []
        self.event = threading.Event()

    def targets(self):
        return self._targets

    def send(self, alert, target):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((target, alert))
        self.event.set()


def wait_sent(channel, count):
    for _ in range(100):
        if len(channel.sent) >= count:
            return
        channel.event.wait(0.05)
        channel.event.clear()
    raise AssertionError(f"{channel.name}: expected {count} deliveries, got {channel.sent}")


def no_backoff(n, monkeypatch):
    monkeypatch.setattr(n._stop, "wait", lambda delay: None)


# -- dispatching ----------------------------------------------------------------------------


def test_alert_goes_to_every_channel_and_target():
    sms = FakeChannel("sms", ["+48600100200", "+48600100201"])
    mail = FakeChannel("mail")
    n = Notifier([sms, mail], "Alarm {time}").start()
    assert n.intrusion(when=1_000_000, image=b"jpeg")
    wait_sent(sms, 2)
    wait_sent(mail, 1)
    n.stop()
    assert [t for t, _ in sms.sent] == ["+48600100200", "+48600100201"]
    alert = mail.sent[0][1]
    assert alert.text.startswith("Alarm ") and len(alert.text) == len("Alarm 2000-01-01 00:00:00")
    assert alert.image == b"jpeg" and alert.time == 1_000_000


def test_failing_channel_does_not_delay_the_others(monkeypatch):
    stuck = threading.Event()

    class Hanging(FakeChannel):
        def send(self, alert, target):
            stuck.wait(5)  # e.g. a router that does not answer
            super().send(alert, target)

    sms, telegram = Hanging("sms"), FakeChannel("telegram")
    n = Notifier([sms, telegram], "x").start()
    n.intrusion()
    wait_sent(telegram, 1)  # delivered while SMS still hangs
    assert sms.sent == []
    stuck.set()
    n.stop()


def test_transient_error_is_retried(monkeypatch):
    mail = FakeChannel("mail", errors=[ChannelError("network"), RuntimeError("bug in a channel")])
    n = Notifier([mail], "x")
    no_backoff(n, monkeypatch)
    n.start()
    n.intrusion()
    wait_sent(mail, 1)
    n.stop()


def test_permanent_error_is_not_retried(monkeypatch):
    telegram = FakeChannel("telegram", [1, 2], errors=[ChannelError("chat not found", permanent=True)])
    n = Notifier([telegram], "x")
    no_backoff(n, monkeypatch)
    n.start()
    n.intrusion()
    wait_sent(telegram, 1)
    n.stop()
    assert [t for t, _ in telegram.sent] == [2]  # chat 1 dropped at once, chat 2 still delivered


def test_dropped_after_retry_window(monkeypatch):
    clock = [1000.0]
    mail = FakeChannel("mail", errors=[ChannelError("down")] * 100)
    n = Notifier([mail], "x", retry_for=20, clock=lambda: clock[0])

    def fake_wait(delay):
        clock[0] += delay

    monkeypatch.setattr(n._stop, "wait", fake_wait)
    alert = notifier_module.Alert("x", clock[0])
    assert n._deliver(mail, None, alert) is False
    assert mail.sent == [] and clock[0] - 1000.0 <= 20


def test_retry_after_is_respected(monkeypatch):
    waits = []
    telegram = FakeChannel("telegram", errors=[ChannelError("Too Many Requests", retry_after=7)])
    n = Notifier([telegram], "x")
    monkeypatch.setattr(n._stop, "wait", waits.append)
    assert n._deliver(telegram, None, notifier_module.Alert("x", n.clock()))
    assert waits == [7]


def test_cooldown_and_daily_limit_are_shared():
    n = Notifier([FakeChannel("sms"), FakeChannel("mail")], "x", cooldown=600, max_per_day=2)
    t = 1_000_000.0
    assert n.intrusion(when=t)
    assert not n.intrusion(when=t + 599)  # cooldown
    assert n.intrusion(when=t + 600)
    assert not n.intrusion(when=t + 1300)  # daily limit
    assert n.intrusion(when=t + 86400)  # next day
    assert n._queues["sms"].qsize() == 3 and n._queues["mail"].qsize() == 3


def test_no_channels():
    n = Notifier([], "x").start()
    assert not n.enabled and not n.intrusion()
    n.stop()


def test_broken_template_still_sends():
    assert format_text("Alarm {czas}", 0).startswith("Alarm {czas} ")
    assert format_text("Alarm {time}", 0) != "Alarm {time}"


# -- channel list ---------------------------------------------------------------------------


def test_build_channels_in_configured_order():
    cfg = Config(notify_channels=("ntfy", "telegram", "sms", "mail"), **SMS, **MAIL, **TELEGRAM, **NTFY)
    assert [c.name for c in build_channels(cfg)] == ["ntfy", "telegram", "sms", "mail"]


def test_unconfigured_channels_are_skipped(caplog):
    cfg = Config(notify_channels=("sms", "mail", "telegram"), **TELEGRAM)
    with caplog.at_level(logging.WARNING):
        channels = build_channels(cfg)
    assert [c.name for c in channels] == ["telegram"]
    assert "sms is not configured (missing SMS_NUMBERS, SMS_ROUTER_URL, SMS_USER, SMS_PASSWORD)" in caplog.text
    assert "mail is not configured (missing UPLOAD_URL, UPLOAD_SECRET)" in caplog.text


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"sms_router_url": "ftp://router"}, "sms disabled: Bad SMS_ROUTER_URL"),
        ({"telegram_bot_token": "not-a-token"}, "telegram disabled: TELEGRAM_BOT_TOKEN does not look"),
    ],
)
def test_broken_channel_setup_is_skipped(caplog, overrides, message):
    cfg = Config(**{**SMS, **MAIL, **TELEGRAM, **overrides})
    with caplog.at_level(logging.WARNING):
        channels = build_channels(cfg)
    assert len(channels) == 2 and message in caplog.text
    assert TOKEN not in caplog.text


def test_unknown_names_and_aliases(caplog):
    cfg = Config(notify_channels=("whatsapp", "email", "tg", "mail"), **MAIL, **TELEGRAM)
    with caplog.at_level(logging.WARNING):
        channels = build_channels(cfg)
    assert [c.name for c in channels] == ["mail", "telegram"]  # duplicate "mail" ignored
    assert "'whatsapp' is unknown" in caplog.text


def test_create_notifier_uses_alert_settings():
    cfg = Config(alert_text="T {time}", alert_cooldown=5, alert_max_per_day=3, alert_retry_for=60, **MAIL)
    n = create_notifier(cfg)
    assert n.enabled and n.text == "T {time}"
    assert (n.cooldown, n.max_per_day, n.retry_for) == (5, 3, 60)
    assert not create_notifier(Config()).enabled  # nothing configured: runs, sends nothing


# -- config ---------------------------------------------------------------------------------


def test_channel_names_parsing(monkeypatch):
    assert _names("SMS, mail;telegram ") == ("sms", "mail", "telegram")
    assert _names("none") == ()
    monkeypatch.setenv("NOTIFY_CHANNELS", "telegram,sms")
    assert Config.from_env().notify_channels == ("telegram", "sms")
    monkeypatch.delenv("NOTIFY_CHANNELS")
    assert Config.from_env().notify_channels == ("sms", "mail", "telegram", "ntfy")


def test_chat_ids_parsing():
    assert _chat_ids("123456, -1001234567890 123456; abc") == (123456, -1001234567890)


def test_secrets_not_in_repr(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", "987654321")
    monkeypatch.setenv("UPLOAD_SECRET", "upload-secret-value")
    text = repr(Config.from_env())
    assert TOKEN not in text and "987654321" not in text and "upload-secret-value" not in text


# -- CLI ------------------------------------------------------------------------------------


def test_cli_test_sends_to_the_named_channel(monkeypatch, capsys):
    telegram = FakeChannel("telegram", [111])
    monkeypatch.setattr(
        notifier_module, "build_channels", lambda cfg, names: [telegram] if names == ["telegram"] else []
    )
    with pytest.raises(SystemExit) as e:
        notifier_module.main(["test", "tg"])
    assert e.value.code == 0
    alert = telegram.sent[0][1]
    assert alert.test and "test" in alert.text
    assert "sent:   telegram" in capsys.readouterr().out


def test_cli_test_reports_failures(monkeypatch, capsys):
    mail = FakeChannel("mail", errors=[ChannelError("mail not configured", permanent=True)])
    monkeypatch.setattr(notifier_module, "build_channels", lambda cfg, names: [mail])
    with pytest.raises(SystemExit) as e:
        notifier_module.main(["test"])
    assert e.value.code == 1
    assert "FAILED: mail - mail not configured" in capsys.readouterr().out


def test_cli_ntfy_topic(capsys):
    notifier_module.main(["ntfy-topic"])
    assert capsys.readouterr().out.startswith("NTFY_TOPIC=sentinelpi-")


def test_cli_without_channels(monkeypatch):
    monkeypatch.setattr(notifier_module, "build_channels", lambda cfg, names: [])
    with pytest.raises(SystemExit, match="No alert channel"):
        notifier_module.main(["test"])


def test_motion_notifier_has_its_own_channels_texts_and_limits():
    cfg = Config(**SMS, **MAIL, **NTFY)
    n = create_motion_notifier(cfg)
    assert [c.name for c in n.channels] == ["mail", "ntfy"]  # no SMS for motion by default
    mail, ntfy = n.channels
    assert mail.subject == cfg.motion_mail_subject
    assert (ntfy.title, ntfy.priority) == ("SentinelPi: ruch", 4)
    assert n.text == "SentinelPi: wykryto ruch {time}"
    assert (n.cooldown, n.max_per_day, n.name) == (600.0, 20, "motion")
    person = create_notifier(cfg)
    assert [c.name for c in person.channels] == ["sms", "mail", "ntfy"]
    assert (person.channels[2].title, person.channels[2].priority) == ("SentinelPi: ALARM", 5)


def test_motion_channels_none(monkeypatch):
    monkeypatch.setenv("MOTION_CHANNELS", "none")
    assert not create_motion_notifier(Config.from_env()).enabled
