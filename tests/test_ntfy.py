import json
import logging
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.alerts.base import Alert, NotConfigured
from app.alerts.ntfy import TOPIC_RE, NtfyChannel, NtfyError, new_topic
from app.config import Config

TOPIC = "sentinelpi-abcdefghijklmnopqrstuvwx"


class FakeNtfy:
    """ntfy publish endpoint: PUT/POST /<topic>?title=&message=&priority=&tags=&filename=."""

    def __init__(self):
        self.messages = []  # (method, topic, params, body, authorization)
        self.token = ""  # required Bearer token, "" = open topic
        self.attachments = True
        self.next_status = []
        server = self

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

            def _publish(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                path, _, query = self.path.partition("?")
                params = dict(urllib.parse.parse_qsl(query))
                auth = self.headers.get("Authorization", "")
                if server.next_status:
                    status = server.next_status.pop(0)
                    return self._reply(status, {"code": status * 100, "http": status, "error": "server says no"})
                if server.token and auth != "Bearer " + server.token:
                    return self._reply(403, {"code": 40301, "http": 403, "error": "forbidden"})
                if "filename" in params and not server.attachments:
                    return self._reply(400, {"code": 40014, "http": 400, "error": "attachments not allowed"})
                server.messages.append((self.command, path.lstrip("/"), params, body, auth))
                self._reply(200, {"id": str(len(server.messages)), "event": "message"})

            do_PUT = do_POST = _publish

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def ntfy():
    s = FakeNtfy()
    yield s
    s.close()


def test_text_alert(ntfy):
    NtfyChannel(ntfy.url, TOPIC).send(Alert("Alarm: wykryto osobę 2026-12-07", 0), None)
    method, topic, params, body, _ = ntfy.messages[0]
    assert (method, topic, body) == ("POST", TOPIC, b"")
    assert params == {
        "title": "SentinelPi: ALARM",
        "message": "Alarm: wykryto osobę 2026-12-07",  # Polish letters survive the query string
        "priority": "5",
        "tags": "rotating_light",
    }


def test_snapshot_is_not_sent_by_default(ntfy):
    NtfyChannel(ntfy.url, TOPIC).send(Alert("Alarm", 0, b"\xff\xd8 jpeg \xff\xd9"), None)
    method, _, params, body, _ = ntfy.messages[0]
    assert (method, body) == ("POST", b"") and "filename" not in params and params["message"] == "Alarm"


def test_snapshot_is_attached_when_enabled(ntfy):
    jpeg = b"\xff\xd8 jpeg \xff\xd9"
    NtfyChannel(ntfy.url, TOPIC, priority=4, image=True).send(Alert("Alarm", 0, jpeg), None)
    method, _, params, body, _ = ntfy.messages[0]
    assert method == "PUT" and body == jpeg
    assert params["filename"] == "alarm.jpg" and params["message"] == "Alarm" and params["priority"] == "4"


def test_falls_back_to_text_when_attachments_are_refused(ntfy, caplog):
    ntfy.attachments = False
    with caplog.at_level(logging.WARNING):
        NtfyChannel(ntfy.url, TOPIC, image=True).send(Alert("Alarm", 0, b"jpeg"), None)
    assert [(m[0], m[3]) for m in ntfy.messages] == [("POST", b"")]
    assert "sending the text only" in caplog.text


def test_test_alert_is_not_urgent(ntfy):
    NtfyChannel(ntfy.url, TOPIC).send(Alert("t", 0, test=True), None)
    params = ntfy.messages[0][2]
    assert params["priority"] == "3" and params["title"] == "SentinelPi: test"


def test_token_is_sent(ntfy):
    ntfy.token = "tk_secret"
    NtfyChannel(ntfy.url, TOPIC, token="tk_secret").send(Alert("x", 0), None)
    assert ntfy.messages[0][4] == "Bearer tk_secret"


def test_wrong_token_is_permanent(ntfy):
    ntfy.token = "tk_secret"
    with pytest.raises(NtfyError, match="HTTP 403 - forbidden") as e:
        NtfyChannel(ntfy.url, TOPIC, token="tk_other").send(Alert("x", 0), None)
    assert e.value.permanent


@pytest.mark.parametrize("status", [429, 500, 502])
def test_rate_limit_and_server_errors_are_retried(ntfy, status):
    ntfy.next_status.append(status)
    with pytest.raises(NtfyError) as e:
        NtfyChannel(ntfy.url, TOPIC).send(Alert("x", 0), None)
    assert not e.value.permanent


def test_unreachable():
    with pytest.raises(NtfyError, match="unreachable") as e:
        NtfyChannel("http://127.0.0.1:1", TOPIC, timeout=2).send(Alert("x", 0), None)
    assert not e.value.permanent


def test_bad_settings_are_rejected():
    with pytest.raises(ValueError, match="NTFY_URL"):
        NtfyChannel("ftp://ntfy.sh", TOPIC)
    with pytest.raises(ValueError, match="NTFY_TOPIC"):
        NtfyChannel("https://ntfy.sh", "has/slash")


def test_short_public_topic_warns(caplog):
    with caplog.at_level(logging.WARNING):
        NtfyChannel("https://ntfy.sh", "alarm")
    assert "NTFY_TOPIC is short" in caplog.text


def test_new_topic_is_random_and_valid():
    a, b = new_topic(), new_topic()
    assert a != b and TOPIC_RE.fullmatch(a) and len(a) >= 30


def test_from_config():
    channel = NtfyChannel.from_config(Config(ntfy_topic=TOPIC, ntfy_url="https://ntfy.example.org/"))
    assert channel.describe() == "ntfy (ntfy.example.org)" and channel.priority == 5 and not channel.image
    assert NtfyChannel.from_config(Config(ntfy_topic=TOPIC, ntfy_image=True)).image
    with pytest.raises(NotConfigured, match="NTFY_TOPIC"):
        NtfyChannel.from_config(Config())


def test_topic_not_in_repr(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", TOPIC)
    monkeypatch.setenv("NTFY_TOKEN", "tk_secret")
    text = repr(Config.from_env())
    assert TOPIC not in text and "tk_secret" not in text


def test_custom_title(ntfy):
    NtfyChannel(ntfy.url, TOPIC, priority=4, title="SentinelPi: ruch").send(Alert("ruch", 0), None)
    params = ntfy.messages[0][2]
    assert (params["title"], params["priority"]) == ("SentinelPi: ruch", "4")
