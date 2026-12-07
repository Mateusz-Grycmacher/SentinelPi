"""Telegram alerts through a bot (Bot API, https://core.telegram.org/bots/api).

The alert goes to every chat in TELEGRAM_CHAT_IDS, with the snapshot as a photo when there is one.
The bot only sends: it never reads or answers messages, except for the one-off
``python3 -m app.notifier telegram-chats`` that lists the chats which wrote to it (to find the ids).
A bot cannot start a conversation, so every recipient must open the bot and press Start first.

The token is part of the API URL; it is never logged and is removed from error messages.

Test:  python3 -m app.notifier test telegram
"""

import json
import re
import secrets
import urllib.error
import urllib.request

from .base import Channel, ChannelError, NotConfigured

API_URL = "https://api.telegram.org"
TOKEN_RE = re.compile(r"[0-9]+:[A-Za-z0-9_-]{30,}")
PERMANENT_STATUS = {400, 401, 403, 404}  # bad chat id, revoked token, bot blocked by the user
CAPTION_LIMIT = 1024


class TelegramChannel(Channel):
    name = "telegram"

    def __init__(self, token, chat_ids, api_url=API_URL, timeout=30):
        if not TOKEN_RE.fullmatch(token):
            raise ValueError("TELEGRAM_BOT_TOKEN does not look like a bot token (123456789:AA...)")
        self._token = token
        self.chat_ids = tuple(chat_ids)
        self.api_url, self.timeout = api_url.rstrip("/"), timeout

    def targets(self):
        return self.chat_ids

    def label(self, target):
        return f"telegram chat {target}"

    def describe(self):
        return f"telegram ({len(self.chat_ids)} chat(s))"

    def send(self, alert, target):
        if alert.image:
            fields = {"chat_id": str(target), "caption": alert.text[:CAPTION_LIMIT]}
            self._call("sendPhoto", fields, ("photo", "alarm.jpg", alert.image))
        else:
            self._call("sendMessage", {"chat_id": target, "text": alert.text})

    def chats(self):
        """Chats that wrote to the bot recently: [(id, type, name)]."""
        seen = {}
        for update in self._call("getUpdates", {"timeout": 0}):
            for key in ("message", "edited_message", "channel_post", "my_chat_member"):
                chat = (update.get(key) or {}).get("chat")
                if chat and "id" in chat:
                    name = chat.get("title") or " ".join(filter(None, (chat.get("first_name"), chat.get("last_name"))))
                    seen[chat["id"]] = (chat["id"], chat.get("type", "?"), name or chat.get("username", ""))
        return list(seen.values())

    # -- transport -------------------------------------------------------------------------
    def _call(self, method, fields, file=None):
        url = f"{self.api_url}/bot{self._token}/{method}"
        if file:
            body, content_type = _multipart(fields, *file)
        else:
            body, content_type = json.dumps(fields).encode(), "application/json"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": content_type}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ChannelError(self._clean(f"telegram unreachable: {e}")) from None
        try:
            content = json.loads(raw)
        except ValueError:
            content = {}
        if not isinstance(content, dict):
            content = {}
        if status == 200 and content.get("ok") is True:
            return content.get("result")
        description = self._clean(str(content.get("description") or "no description"))
        retry_after = (content.get("parameters") or {}).get("retry_after")
        raise ChannelError(
            f"{method}: HTTP {status} - {description}",
            permanent=status in PERMANENT_STATUS,
            retry_after=float(retry_after) if isinstance(retry_after, (int, float)) else None,
        )

    def _clean(self, text):
        return text.replace(self._token, "<token>")

    @classmethod
    def from_config(cls, cfg):
        required = {"TELEGRAM_BOT_TOKEN": cfg.telegram_bot_token, "TELEGRAM_CHAT_IDS": cfg.telegram_chat_ids}
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise NotConfigured(", ".join(missing))
        return cls(cfg.telegram_bot_token, cfg.telegram_chat_ids, cfg.telegram_api_url, cfg.telegram_timeout)


def _multipart(fields, file_field, filename, data):
    boundary = "sentinelpi-" + secrets.token_hex(12)
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        "Content-Type: image/jpeg\r\n\r\n".encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
