import json
import urllib.request

import pytest

from app.alerts.base import Alert, ChannelError, NotConfigured
from app.alerts.mail import MailChannel, send_mail
from app.config import Config
from tests.test_uploader import SECRET, FakeAppsScript


@pytest.fixture
def server():
    s = FakeAppsScript()
    yield s
    s.close()


def channel_for(server, secret=SECRET):
    return MailChannel(server.url, secret, "SentinelPi: ALARM {time}", timeout=5)


def test_mail_with_snapshot(server):
    jpeg = b"\xff\xd8 jpeg \xff\xd9"
    channel_for(server).send(Alert("Alarm: wykryto osobę", 1_000_000, jpeg), None)
    subject, text, image = server.mails[0]
    assert subject.startswith("SentinelPi: ALARM 1970-01-") and text == "Alarm: wykryto osobę" and image == jpeg
    request = server.requests[0]
    assert SECRET not in json.dumps(request)  # only the signature is sent
    assert "to" not in request and "recipients" not in request  # recipients live in the script


def test_mail_without_snapshot_and_test_subject(server):
    channel_for(server).send(Alert("x", 0, test=True), None)
    subject, _, image = server.mails[0]
    assert subject.startswith("[TEST] SentinelPi") and image is None


def test_wrong_secret(server):
    with pytest.raises(ChannelError, match="unauthorized") as e:
        channel_for(server, "other").send(Alert("x", 0), None)
    assert not e.value.permanent and server.mails == []


def test_signature_covers_the_text(server):
    send_mail(server.url, SECRET, "s", "original", timeout=5)
    body = dict(server.requests[0], text="changed", nonce="ab" * 16)
    req = urllib.request.Request(server.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert json.loads(resp.read()) == {"ok": False, "error": "unauthorized"}
    assert len(server.mails) == 1


def test_upload_signature_cannot_be_used_for_mail(server, tmp_path):
    from app.uploader import upload_file

    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    upload_file(server.url, SECRET, f, timeout=5)
    body = dict(server.requests[0], action="mail", subject="s", text="t", imageSha256="", nonce="cd" * 16)
    req = urllib.request.Request(server.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert json.loads(resp.read())["error"] == "unauthorized"


def test_missing_recipients_is_permanent(server):
    server.mail_to = []
    with pytest.raises(ChannelError, match="mail not configured") as e:
        channel_for(server).send(Alert("x", 0), None)
    assert e.value.permanent


def test_too_large_snapshot_is_dropped_not_the_mail(server, monkeypatch):
    monkeypatch.setattr("app.alerts.mail.MAX_IMAGE_BYTES", 4)
    channel_for(server).send(Alert("x", 0, b"12345"), None)
    assert server.mails[0][2] is None


def test_from_config():
    cfg = Config(upload_url="https://script.google.com/macros/s/x/exec", upload_secret="s", mail_subject="S {time}")
    assert MailChannel.from_config(cfg).subject == "S {time}"
    with pytest.raises(NotConfigured, match="UPLOAD_SECRET"):
        MailChannel.from_config(Config(upload_url="https://x"))
