import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import uploader
from app.uploader import Uploader, UploadError, upload_file

SECRET = "test-secret"


class FakeAppsScript:
    """Python port of the checks in tools/drive_upload.gs, behind the same POST -> 302 -> GET flow."""

    def __init__(self):
        self.files, self.requests, self.nonces = {}, [], set()
        self.mails = []  # (subject, text, image bytes or None)
        self.mail_to = ["owner@example.com"]  # MAIL_TO script property
        self.fail_next = []  # errors returned (instead of the checks) for the next requests
        self.raw_reply = None
        self._replies, self._lock = {}, threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with server._lock:
                    server.requests.append(body)
                    reply = server.handle(body)
                    key = str(len(server.requests))
                    server._replies[key] = reply
                self.send_response(302)
                self.send_header("Location", "/reply/" + key)
                self.end_headers()

            def do_GET(self):
                payload = server._replies.pop(self.path.rsplit("/", 1)[1])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/exec"
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def handle(self, req):
        if self.raw_reply is not None:
            return self.raw_reply
        if self.fail_next:
            return {"ok": False, "error": self.fail_next.pop(0)}
        if req.get("action") == "mail":
            return self.handle_mail(req)
        msg = "\n".join([str(req["ts"]), req["nonce"], req["name"], req["mimeType"], req["sha256"]])
        expected = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, req["sig"]):
            return {"ok": False, "error": "unauthorized"}
        if abs(time.time() - req["ts"]) > 300:
            return {"ok": False, "error": "stale request"}
        data = base64.b64decode(req["data"])
        if hashlib.sha256(data).hexdigest() != req["sha256"]:
            return {"ok": False, "error": "checksum mismatch"}
        if req["nonce"] in self.nonces:
            return {"ok": False, "error": "replay"}
        self.nonces.add(req["nonce"])
        if req["name"] in self.files:
            return {"ok": True, "duplicate": True}
        self.files[req["name"]] = data
        return {"ok": True}

    def handle_mail(self, req):
        def sha(text):
            return hashlib.sha256(text.encode()).hexdigest()

        parts = [str(req["ts"]), req["nonce"], "action:mail", sha(req["subject"]), sha(req["text"]), req["imageSha256"]]
        expected = hmac.new(SECRET.encode(), "\n".join(parts).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, req["sig"]):
            return {"ok": False, "error": "unauthorized"}
        if abs(time.time() - req["ts"]) > 300:
            return {"ok": False, "error": "stale request"}
        image = None
        if req["imageSha256"]:
            image = base64.b64decode(req["image"])
            if hashlib.sha256(image).hexdigest() != req["imageSha256"]:
                return {"ok": False, "error": "checksum mismatch"}
        if not self.mail_to:
            return {"ok": False, "error": "mail not configured"}
        if req["nonce"] in self.nonces:
            return {"ok": False, "error": "replay"}
        self.nonces.add(req["nonce"])
        self.mails.append((req["subject"], req["text"], image))
        return {"ok": True}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    srv = FakeAppsScript()
    yield srv
    srv.close()


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# --- upload_file -----------------------------------------------------------------------


def test_upload_is_signed_and_intact(server, tmp_path):
    path = tmp_path / "20261207-120000_p01.mp4"
    path.write_bytes(bytes(range(256)) * 100)
    assert upload_file(server.url, SECRET, path) == {"ok": True}
    assert server.files[path.name] == path.read_bytes()
    req = server.requests[0]
    assert req["mimeType"] == "video/mp4"
    assert SECRET not in json.dumps(req)  # only the signature leaves the device


def test_every_request_has_a_fresh_nonce(server, tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    upload_file(server.url, SECRET, path)
    assert upload_file(server.url, SECRET, path) == {"ok": True, "duplicate": True}
    assert server.requests[0]["nonce"] != server.requests[1]["nonce"]


def test_wrong_secret_is_rejected(server, tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    with pytest.raises(UploadError, match="unauthorized") as exc:
        upload_file(server.url, "other-secret", path)
    assert not exc.value.permanent
    assert server.files == {}


def test_signature_covers_the_file_name(server, tmp_path):
    """A captured request cannot be replayed under another name or later."""
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    upload_file(server.url, SECRET, path)
    captured = server.requests[0]

    def post(body):
        req = urllib.request.Request(server.url, data=json.dumps(body).encode(), method="POST")
        return json.loads(urllib.request.urlopen(req).read())

    assert post(captured)["error"] == "replay"
    assert post(dict(captured, name="b.jpg", nonce="ab" * 16))["error"] == "unauthorized"
    assert post(dict(captured, ts=captured["ts"] - 3600, nonce="cd" * 16))["error"] == "unauthorized"


def test_stale_request_hints_at_clock(server, tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    server.fail_next = ["stale request"]
    with pytest.raises(UploadError, match="NTP"):
        upload_file(server.url, SECRET, path)


@pytest.mark.parametrize("error, permanent", [("bad name", True), ("daily limit", False), ("replay", False)])
def test_permanent_vs_transient_errors(server, tmp_path, error, permanent):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    server.fail_next = [error]
    with pytest.raises(UploadError) as exc:
        upload_file(server.url, SECRET, path)
    assert exc.value.permanent is permanent


def test_unexpected_response(server, tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    server.raw_reply = b"<html>Sign in</html>"
    with pytest.raises(UploadError, match="unexpected response"):
        upload_file(server.url, SECRET, path)


def test_network_error(tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"jpeg")
    with pytest.raises(UploadError, match="network") as exc:
        upload_file("http://127.0.0.1:9/exec", SECRET, path, timeout=2)
    assert not exc.value.permanent


def test_too_large_is_not_sent(server, tmp_path, monkeypatch):
    monkeypatch.setattr(uploader, "MAX_UPLOAD_BYTES", 10)
    path = tmp_path / "a.mp4"
    path.write_bytes(b"x" * 11)
    with pytest.raises(UploadError) as exc:
        upload_file(server.url, SECRET, path)
    assert exc.value.permanent
    assert server.requests == []


# --- Uploader queue --------------------------------------------------------------------


def put(root, name, data=b"data"):
    outbox = root / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / name).write_bytes(data)


def names(path):
    return sorted(p.name for p in path.iterdir())


def test_queue_uploads_in_order_and_moves_files(server, tmp_path):
    put(tmp_path, "20261207-120000_p02.mp4")
    put(tmp_path, "20261207-120000_alarm.jpg")
    put(tmp_path, "20261207-120000_p01.mp4")
    up = Uploader(tmp_path, server.url, SECRET).start()
    try:
        assert wait_until(lambda: len(server.files) == 3 and not any((tmp_path / "outbox").iterdir()))
    finally:
        up.stop()
    assert [r["name"] for r in server.requests] == sorted(server.files)
    assert names(tmp_path / "uploaded") == sorted(server.files)
    assert wait_until(lambda: up.pending == 0)


def test_notify_wakes_up_idle_uploader(server, tmp_path):
    up = Uploader(tmp_path, server.url, SECRET).start()
    try:
        time.sleep(0.2)  # idle, waiting for work
        put(tmp_path, "late.jpg")
        up.notify()
        assert wait_until(lambda: "late.jpg" in server.files, timeout=3)
    finally:
        up.stop()


def test_rejected_file_goes_to_failed(server, tmp_path):
    put(tmp_path, "bad.jpg")
    put(tmp_path, "good.jpg")
    server.fail_next = ["bad name"]
    up = Uploader(tmp_path, server.url, SECRET).start()
    try:
        assert wait_until(lambda: "good.jpg" in server.files)
    finally:
        up.stop()
    assert names(tmp_path / "failed") == ["bad.jpg"]


def test_transient_error_keeps_file_for_retry(server, tmp_path):
    put(tmp_path, "a.jpg")
    server.fail_next = ["daily limit"]
    up = Uploader(tmp_path, server.url, SECRET).start()
    try:
        assert wait_until(lambda: len(server.requests) == 1)
        time.sleep(0.2)
        assert names(tmp_path / "outbox") == ["a.jpg"]
        assert up.pending == 1
    finally:
        up.stop()


def test_without_credentials_files_stay_queued(tmp_path):
    put(tmp_path, "a.jpg")
    up = Uploader(tmp_path, "", "").start()
    assert not up._thread.is_alive()
    assert names(tmp_path / "outbox") == ["a.jpg"]


def test_prune_keeps_newest_uploaded_files(tmp_path):
    up = Uploader(tmp_path, "", "", keep_mb=2.5 / 1024)  # 2.5 kB
    uploaded = tmp_path / "uploaded"
    for i, name in enumerate(["old", "mid", "new"]):
        (uploaded / name).write_bytes(b"x" * 1024)
        t = 1_000_000 + i
        os.utime(uploaded / name, (t, t))
    up._prune()
    assert names(uploaded) == ["mid", "new"]
