import json
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.alerts.base import Alert, ChannelError, NotConfigured
from app.alerts.telegram import TelegramChannel
from app.config import Config

TOKEN = "123456789:AAH" + "x" * 32


class FakeBotApi:
    """Bot API subset: sendMessage, sendPhoto, getUpdates."""

    def __init__(self):
        self.calls = []  # (method, fields, photo bytes or None)
        self.chats = {111, -100222}
        self.next_errors = []  # (status, body) for the next calls
        self.updates = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                prefix, _, method = self.path.rpartition("/")
                if prefix != f"/bot{TOKEN}":
                    return self._reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
                fields, photo = api.parse(self.headers["Content-Type"], raw)
                api.calls.append((method, fields, photo))
                if api.next_errors:
                    return self._reply(*api.next_errors.pop(0))
                if method == "getUpdates":
                    return self._reply(200, {"ok": True, "result": api.updates})
                if int(fields["chat_id"]) not in api.chats:
                    return self._reply(
                        400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
                    )
                self._reply(200, {"ok": True, "result": {"message_id": len(api.calls)}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    @staticmethod
    def parse(content_type, raw):
        if content_type.startswith("application/json"):
            return json.loads(raw), None
        msg = BytesParser(policy=HTTP).parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + raw)
        fields, photo = {}, None
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                photo = part.get_payload(decode=True)
            else:
                fields[name] = part.get_payload(decode=True).decode("utf-8").strip()
        return fields, photo

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def api():
    a = FakeBotApi()
    yield a
    a.close()


def channel_for(api, chats=(111,), token=TOKEN):
    return TelegramChannel(token, chats, api_url=api.url, timeout=5)


def test_text_message(api):
    channel_for(api).send(Alert("Alarm: wykryto osobę", 0), 111)
    assert api.calls == [("sendMessage", {"chat_id": 111, "text": "Alarm: wykryto osobę"}, None)]


def test_photo_with_caption(api):
    jpeg = b"\xff\xd8\xff\xe0 fake jpeg \x00\x01\xff\xd9"
    channel_for(api).send(Alert("Alarm: wykryto osobę", 0, jpeg), -100222)
    method, fields, photo = api.calls[0]
    assert method == "sendPhoto" and photo == jpeg
    assert fields == {"chat_id": "-100222", "caption": "Alarm: wykryto osobę"}


def test_unknown_chat_is_permanent(api):
    with pytest.raises(ChannelError, match="chat not found") as e:
        channel_for(api).send(Alert("x", 0), 999)
    assert e.value.permanent


def test_rate_limit_gives_retry_after(api):
    api.next_errors.append(
        (429, {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 12}})
    )
    with pytest.raises(ChannelError) as e:
        channel_for(api).send(Alert("x", 0), 111)
    assert not e.value.permanent and e.value.retry_after == 12


def test_server_error_is_transient(api):
    api.next_errors.append((502, {}))
    with pytest.raises(ChannelError, match="HTTP 502") as e:
        channel_for(api).send(Alert("x", 0), 111)
    assert not e.value.permanent


def test_wrong_token_is_permanent_and_not_leaked(api):
    other = "987654321:BBB" + "y" * 32
    with pytest.raises(ChannelError) as e:
        channel_for(api, token=other).send(Alert("x", 0), 111)
    assert e.value.permanent and other not in str(e.value)


def test_unreachable_api_does_not_leak_token():
    channel = TelegramChannel(TOKEN, (111,), api_url="http://127.0.0.1:1", timeout=2)
    with pytest.raises(ChannelError, match="unreachable") as e:
        channel.send(Alert("x", 0), 111)
    assert TOKEN not in str(e.value) and not e.value.permanent


def test_chats_lists_who_wrote_to_the_bot(api):
    api.updates = [
        {"update_id": 1, "message": {"chat": {"id": 111, "type": "private", "first_name": "Jan", "last_name": "K"}}},
        {"update_id": 2, "message": {"chat": {"id": 111, "type": "private", "first_name": "Jan", "last_name": "K"}}},
        {"update_id": 3, "my_chat_member": {"chat": {"id": -100222, "type": "supergroup", "title": "Dom"}}},
    ]
    assert channel_for(api).chats() == [(111, "private", "Jan K"), (-100222, "supergroup", "Dom")]


def test_bad_token_is_rejected_at_setup():
    with pytest.raises(ValueError):
        TelegramChannel("not-a-token", (111,))


def test_from_config():
    channel = TelegramChannel.from_config(Config(telegram_bot_token=TOKEN, telegram_chat_ids=(111, 222)))
    assert channel.targets() == (111, 222)
    with pytest.raises(NotConfigured, match="TELEGRAM_CHAT_IDS"):
        TelegramChannel.from_config(Config(telegram_bot_token=TOKEN))
