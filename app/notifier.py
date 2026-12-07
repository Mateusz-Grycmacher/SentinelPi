"""Intrusion alerts through the channels listed in NOTIFY_CHANNELS (default: sms, mail, telegram, ntfy).

A channel that is not configured, unknown or fails to set up is skipped with a warning: the
detection, recording and the remaining channels keep working. Every channel has its own background
thread, so a slow or failing one (e.g. SMS retrying for 30 minutes) never delays the others or the
detection loop. A cooldown and a daily limit, shared by all channels, keep a flickering detector
from sending dozens of messages.

    sms       Teltonika router (app/alerts/sms.py, secrets/sms.env)
    mail      Apps Script from tools/drive_upload.gs (app/alerts/mail.py, secrets/upload.env)
    telegram  bot (app/alerts/telegram.py, secrets/telegram.env)
    ntfy      push notifications (app/alerts/ntfy.py, secrets/ntfy.env)

CLI:
    python3 -m app.notifier test [sms|mail|telegram|ntfy ...]   test alert (default: NOTIFY_CHANNELS)
    python3 -m app.notifier fingerprint                     router certificate fingerprint (SMS)
    python3 -m app.notifier telegram-chats                  ids of the chats that wrote to the bot
    python3 -m app.notifier ntfy-topic                      new random ntfy topic name
"""

import dataclasses
import logging
import queue
import sys
import threading
import time

from .alerts.base import Alert, ChannelError, NotConfigured, format_text
from .alerts.mail import MailChannel
from .alerts.ntfy import NtfyChannel, new_topic
from .alerts.sms import SmsChannel, TeltonikaClient
from .alerts.telegram import TelegramChannel

log = logging.getLogger(__name__)

CHANNELS = {"sms": SmsChannel, "mail": MailChannel, "telegram": TelegramChannel, "ntfy": NtfyChannel}
ALIASES = {"email": "mail", "e-mail": "mail", "tg": "telegram"}


def build_channels(cfg, names=None):
    """Channels from ``names`` (default cfg.notify_channels); each problem only skips that channel."""
    channels = []
    for raw in cfg.notify_channels if names is None else names:
        name = ALIASES.get(raw, raw)
        factory = CHANNELS.get(name)
        if factory is None:
            log.warning("Alert channel %r is unknown (known: %s) - skipped", raw, ", ".join(CHANNELS))
            continue
        if any(c.name == name for c in channels):
            continue
        try:
            channels.append(factory.from_config(cfg))
        except NotConfigured as e:
            log.warning("Alert channel %s is not configured (missing %s) - skipped", name, e)
        except Exception as e:  # noqa: BLE001 - e.g. a malformed URL or token: never stop the system
            log.warning("Alert channel %s disabled: %s", name, e)
    return channels


class Notifier:
    def __init__(
        self, channels, text, cooldown=600.0, max_per_day=10, retry_for=1800.0, clock=time.time, name="person"
    ):
        self.name = name
        self.channels = list(channels)
        self.text = text
        self.cooldown, self.max_per_day, self.retry_for = cooldown, max_per_day, retry_for
        self.clock = clock
        self._last_alert = None
        self._day, self._sent_today = None, 0
        self._stop = threading.Event()
        self._queues = {c.name: queue.Queue() for c in self.channels}
        self._threads = [
            threading.Thread(target=self._run, args=(c,), name=f"alert-{name}-{c.name}", daemon=True)
            for c in self.channels
        ]

    @property
    def enabled(self):
        return bool(self.channels)

    def start(self):
        if self.enabled:
            for t in self._threads:
                t.start()
            log.info("%s alerts via: %s", self.name.capitalize(), ", ".join(c.describe() for c in self.channels))
        else:
            log.warning("No %s alert channel available - only recorded", self.name)
        return self

    def stop(self):
        self._stop.set()
        for q in self._queues.values():
            q.put(None)

    def intrusion(self, when=None, image=None):
        """Queue an alert on every channel; False when skipped (no channels, cooldown or daily limit)."""
        if not self.enabled:
            return False
        now = self.clock() if when is None else when
        if self._last_alert is not None and now - self._last_alert < self.cooldown:
            log.info("%s alert skipped: cooldown (%.0f s since the last one)", self.name, now - self._last_alert)
            return False
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if day != self._day:
            self._day, self._sent_today = day, 0
        if self._sent_today >= self.max_per_day:
            log.warning("%s alert skipped: daily limit of %d alerts reached", self.name, self.max_per_day)
            return False
        self._last_alert = now
        self._sent_today += 1
        alert = Alert(format_text(self.text, now), now, image)
        for channel in self.channels:
            for target in channel.targets():
                self._queues[channel.name].put((target, alert))
        return True

    def _run(self, channel):
        q = self._queues[channel.name]
        while not self._stop.is_set():
            job = q.get()
            if job is None:
                return
            self._deliver(channel, *job)

    def _deliver(self, channel, target, alert):
        label = channel.label(target)
        delay = 5.0
        while not self._stop.is_set():
            try:
                channel.send(alert, target)
                log.info("Alert sent: %s", label)
                return True
            except Exception as e:  # noqa: BLE001 - a channel bug must not kill its thread
                permanent = isinstance(e, ChannelError) and e.permanent
                wait = (isinstance(e, ChannelError) and e.retry_after) or delay
                if permanent or self.clock() - alert.time + wait > self.retry_for:
                    log.error("Alert %s dropped: %s", label, e)
                    return False
                log.warning("Alert %s failed: %s - retry in %.0f s", label, e, wait)
                self._stop.wait(wait)
                delay = min(delay * 2, 300.0)
        return False


def create_notifier(cfg):
    """Alerts for a detected person."""
    return Notifier(
        build_channels(cfg),
        cfg.alert_text,
        cooldown=cfg.alert_cooldown,
        max_per_day=cfg.alert_max_per_day,
        retry_for=cfg.alert_retry_for,
    )


def create_motion_notifier(cfg):
    """Alerts for motion: own channels, texts, ntfy priority, cooldown and daily limit."""
    motion_cfg = dataclasses.replace(
        cfg,
        mail_subject=cfg.motion_mail_subject,
        ntfy_title=cfg.motion_ntfy_title,
        ntfy_priority=cfg.motion_ntfy_priority,
    )
    channels = build_channels(motion_cfg, cfg.motion_channels)
    return Notifier(
        channels,
        cfg.motion_alert_text,
        cooldown=cfg.motion_alert_cooldown,
        max_per_day=cfg.motion_alert_max_per_day,
        retry_for=cfg.alert_retry_for,
        name="motion",
    )


# -- CLI ------------------------------------------------------------------------------------
def _test_image():
    """Grey JPEG with a caption, so the photo / attachment path is tested too."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    img = np.full((360, 640, 3), 90, np.uint8)
    cv2.putText(img, "SentinelPi test", (150, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2)
    return cv2.imencode(".jpg", img)[1].tobytes()


def _test(cfg, names):
    channels = build_channels(cfg, names or None)
    if not channels:
        sys.exit("No alert channel configured (see the warnings above)")
    now = time.time()
    alert = Alert(format_text("SentinelPi: test powiadomienia {time}", now), now, _test_image(), test=True)
    failed = False
    for channel in channels:
        for target in channel.targets():
            try:
                channel.send(alert, target)
                print("sent:  ", channel.label(target))
            except ChannelError as e:
                print("FAILED:", channel.label(target), "-", e)
                failed = True
    sys.exit(1 if failed else 0)


def _fingerprint(cfg):
    if not cfg.sms_router_url:
        sys.exit("Set SMS_ROUTER_URL (secrets/sms.env)")
    client = TeltonikaClient(cfg.sms_router_url, "", "", verify_tls=False, timeout=cfg.sms_timeout)
    print("SMS_TLS_FINGERPRINT=" + client.certificate_fingerprint())


def _telegram_chats(cfg):
    if not cfg.telegram_bot_token:
        sys.exit("Set TELEGRAM_BOT_TOKEN (secrets/telegram.env)")
    channel = TelegramChannel(cfg.telegram_bot_token, (), cfg.telegram_api_url, cfg.telegram_timeout)
    chats = channel.chats()
    if not chats:
        print("No messages yet: open the bot in Telegram, press Start (or write anything) and run this again.")
    for chat_id, kind, name in chats:
        print(f"{chat_id}\t{kind}\t{name}")


def _ntfy_topic(cfg):
    print("NTFY_TOPIC=" + new_topic())


def main(argv):
    from .config import Config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    commands = {
        "test": _test,
        "fingerprint": _fingerprint,
        "telegram-chats": _telegram_chats,
        "ntfy-topic": _ntfy_topic,
    }
    if not argv or argv[0] not in commands:
        sys.exit(
            "usage: python3 -m app.notifier test [sms|mail|telegram|ntfy ...] | fingerprint | telegram-chats"
            " | ntfy-topic"
        )
    cfg = Config.from_env()
    try:
        if argv[0] == "test":
            _test(cfg, [ALIASES.get(a, a) for a in argv[1:]])
        else:
            commands[argv[0]](cfg)
    except ChannelError as e:
        sys.exit(f"Failed: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
