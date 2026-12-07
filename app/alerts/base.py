"""Parts shared by the alert channels."""

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Alert:
    text: str  # already formatted, Polish letters kept (SMS transliterates on its own)
    time: float  # epoch seconds of the intrusion
    image: bytes | None = None  # JPEG snapshot, attached where the channel supports it
    test: bool = False


class ChannelError(Exception):
    """A failed delivery. Permanent errors (bad credentials, unknown recipient) are not retried."""

    def __init__(self, message, permanent=False, retry_after=None):
        super().__init__(message)
        self.permanent = permanent
        self.retry_after = retry_after


class NotConfigured(Exception):
    """Raised by ``from_config`` with the names of the missing settings; the channel is skipped."""


class Channel:
    name = ""

    def targets(self):
        """Recipients handled one by one (and retried separately); None = one delivery."""
        return (None,)

    def label(self, target):
        return self.name

    def describe(self):
        return self.name

    def send(self, alert, target):
        raise NotImplementedError


def format_text(template, when):
    """``{time}`` -> local time; a broken template is sent as it is instead of failing the alert."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
    try:
        return template.format(time=stamp)
    except (KeyError, IndexError, ValueError, AttributeError):
        return f"{template} {stamp}"
