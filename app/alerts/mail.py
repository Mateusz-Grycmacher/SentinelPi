"""E-mail alerts sent by the existing Apps Script web app (tools/drive_upload.gs), from your Google account.

The device holds no mail password or token: it sends a request signed with UPLOAD_SECRET, exactly
like the clip uploads, and the script sends the e-mail with MailApp. The recipients are the
MAIL_TO script property, not part of the request, so a stolen device or secret cannot mail anyone
else. The script also enforces a daily limit and appends the link to the Drive folder.

Signed fields: ts, nonce, "action:mail", SHA-256 of the subject, SHA-256 of the text and SHA-256 of
the JPEG snapshot ("" without one). The prefix with ":" cannot be a valid upload file name, so an
upload signature can never be replayed as an e-mail and vice versa.

Test:  python3 -m app.notifier test mail
"""

import base64
import hashlib
import secrets
import time

from ..uploader import UploadError, call_script, sign
from .base import Channel, ChannelError, NotConfigured, format_text

MAIL_PERMANENT_ERRORS = {"bad request", "too large", "mail not configured"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _sha256(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def send_mail(url, secret, subject, text, image=None, timeout=60):
    if image is not None and len(image) > MAX_IMAGE_BYTES:
        image = None  # better an e-mail without the picture than none
    image_digest = _sha256(image) if image else ""
    ts = int(time.time())
    nonce = secrets.token_hex(16)
    body = {
        "action": "mail",
        "subject": subject,
        "text": text,
        "imageSha256": image_digest,
        "ts": ts,
        "nonce": nonce,
        "sig": sign(secret, ts, nonce, "action:mail", _sha256(subject), _sha256(text), image_digest),
    }
    if image:
        body["image"] = base64.b64encode(image).decode("ascii")
    return call_script(url, body, timeout, MAIL_PERMANENT_ERRORS)


class MailChannel(Channel):
    name = "mail"

    def __init__(self, url, secret, subject, timeout=60):
        self.url, self.secret, self.subject, self.timeout = url, secret, subject, timeout

    def describe(self):
        return "mail (recipients: MAIL_TO in the Apps Script)"

    def send(self, alert, target):
        subject = format_text(self.subject, alert.time)
        if alert.test:
            subject = "[TEST] " + subject
        try:
            send_mail(self.url, self.secret, subject, alert.text, alert.image, self.timeout)
        except UploadError as e:
            raise ChannelError(str(e), permanent=e.permanent) from e

    @classmethod
    def from_config(cls, cfg):
        missing = [
            name for name, value in (("UPLOAD_URL", cfg.upload_url), ("UPLOAD_SECRET", cfg.upload_secret)) if not value
        ]
        if missing:
            raise NotConfigured(", ".join(missing))
        return cls(cfg.upload_url, cfg.upload_secret, cfg.mail_subject, cfg.mail_timeout)
