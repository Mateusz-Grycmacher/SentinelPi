"""Push alerts through ntfy (https://ntfy.sh, free app for Android / iOS, no account or phone number).

The device publishes to a topic with one HTTPS request; every phone subscribed to the topic gets the
notification at once. By default only the text is sent, the snapshot goes by e-mail: on the public
ntfy.sh server anyone who knows the topic name can read the recent messages (and post to it), so no
picture of the room should be stored there (NTFY_IMAGE=1 attaches it anyway). The topic must be long
and random
(``python3 -m app.notifier ntfy-topic``) and kept in secrets/ntfy.env. A self-hosted server or a
reserved topic with an access token (NTFY_TOKEN) closes it completely.

Text goes in the URL query (title, message), so non-ASCII letters are sent safely; the image is the body.

Test:  python3 -m app.notifier test ntfy
"""

import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

from .base import Channel, ChannelError, NotConfigured

log = logging.getLogger(__name__)

TOPIC_RE = re.compile(r"[-_A-Za-z0-9]{1,64}")
MIN_PUBLIC_TOPIC = 20  # shorter topics on a public server can be guessed
PERMANENT_STATUS = {400, 401, 403, 404, 413}
PUBLIC_HOSTS = {"ntfy.sh"}


class NtfyError(ChannelError):
    def __init__(self, message, status=None):
        super().__init__(message, permanent=status in PERMANENT_STATUS)
        self.status = status


def new_topic():
    """Random topic name (~140 bits), only characters ntfy allows."""
    return "sentinelpi-" + secrets.token_urlsafe(18)


class NtfyChannel(Channel):
    name = "ntfy"

    def __init__(self, url, topic, token="", priority=5, timeout=30, image=False, title="SentinelPi: ALARM"):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Bad NTFY_URL: {url!r}")
        if not TOPIC_RE.fullmatch(topic):
            raise ValueError("NTFY_TOPIC may contain only letters, digits, - and _ (max 64)")
        self.host = parts.hostname
        if self.host in PUBLIC_HOSTS and not token and len(topic) < MIN_PUBLIC_TOPIC:
            log.warning(
                "NTFY_TOPIC is short: on the public %s anyone who guesses it reads the alerts "
                "(python3 -m app.notifier ntfy-topic makes a random one)",
                self.host,
            )
        self._topic_url = url.rstrip("/") + "/" + topic
        self._token = token
        self.priority = min(max(int(priority), 1), 5)
        self.timeout = timeout
        self.image = image
        self.title = title

    def label(self, target):
        return f"ntfy {self.host}"

    def describe(self):
        return f"ntfy ({self.host})"

    def send(self, alert, target):
        params = {
            "title": "SentinelPi: test" if alert.test else self.title,
            "message": alert.text,
            "priority": "3" if alert.test else str(self.priority),
            "tags": "white_check_mark" if alert.test else "rotating_light",
        }
        if alert.image and self.image:
            try:
                self._publish({**params, "filename": "alarm.jpg"}, alert.image)
                return
            except NtfyError as e:
                # Attachments disabled or too large on this server: the text alone still matters.
                if e.status not in (400, 413):
                    raise
                log.warning("ntfy refused the snapshot (%s), sending the text only", e)
        self._publish(params, b"")

    def _publish(self, params, body):
        url = self._topic_url + "?" + urllib.parse.urlencode(params)
        headers = {"Content-Type": "image/jpeg" if body else "text/plain"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        req = urllib.request.Request(url, data=body, headers=headers, method="PUT" if body else "POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
                return
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise NtfyError(f"ntfy unreachable: {e}") from None
        try:
            error = json.loads(raw).get("error", "")
        except (ValueError, AttributeError):
            error = ""
        raise NtfyError(f"HTTP {status}{' - ' + error if error else ''}", status)

    @classmethod
    def from_config(cls, cfg):
        if not cfg.ntfy_topic:
            raise NotConfigured("NTFY_TOPIC")
        return cls(
            cfg.ntfy_url,
            cfg.ntfy_topic,
            cfg.ntfy_token,
            cfg.ntfy_priority,
            cfg.ntfy_timeout,
            cfg.ntfy_image,
            cfg.ntfy_title,
        )
