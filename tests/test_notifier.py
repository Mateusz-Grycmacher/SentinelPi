import hashlib
import json
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config import Config, _phone_numbers
from app.notifier import SmsError, SmsNotifier, TeltonikaClient, create_notifier, mask_number, to_gsm

USER, PASSWORD = "sentinelpi", "router-pass"


class FakeRouter:
    """RutOS REST API subset: /api/login, /api/modems/status, /api/messages/actions/send."""

    def __init__(self, tls_context=None, legacy=False):
        # legacy: older RutOS 7.x layout (token in ubus_rpc_session, other modem and send paths)
        self.legacy = legacy
        self.modems_path = "/api/mobile/modems/status_basic" if legacy else "/api/modems/status"
        self.send_path = (
            "/api/mobile_utilities/sms_messages/send/actions/send" if legacy else "/api/messages/actions/send"
        )
        self.sent, self.logins, self.requests = [], 0, []
        self.modems = [{"id": "1-1", "primary": False}, {"id": "2-1", "primary": True}]
        self.fail_sends = 0  # next N sends answer 500
        self.expire_next_send = False  # next send answers 401
        self.tokens = set()
        router = self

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

            def _not_implemented(self):
                self._reply(404, {"success": False, "errors": [{"code": 122, "error": "Endpoint not implemented"}]})

            def _authorized(self):
                return self.headers.get("Authorization", "").removeprefix("Bearer ") in router.tokens

            def do_GET(self):
                router.requests.append(("GET", self.path))
                if self.path != router.modems_path:
                    return self._not_implemented()
                if self._authorized():
                    return self._reply(200, {"success": True, "data": router.modems})
                self._reply(401, {"success": False, "errors": [{"error": "Unauthorized access", "code": 120}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                router.requests.append(("POST", self.path))
                if self.path == "/api/login":
                    if body == {"username": USER, "password": PASSWORD}:
                        router.logins += 1
                        token = f"token-{router.logins}"
                        router.tokens.add(token)
                        if router.legacy:
                            reply = {
                                "success": True,
                                "ubus_rpc_session": token,
                                "expires": 299,
                                "data": {"username": USER},
                            }
                        else:
                            reply = {"success": True, "data": {"token": token, "expires": 299}}
                        return self._reply(200, reply)
                    return self._reply(401, {"success": False, "errors": [{"error": "Wrong username or password"}]})
                if self.path == router.send_path:
                    if router.expire_next_send:
                        router.expire_next_send = False
                        router.tokens.clear()
                    if not self._authorized():
                        return self._reply(401, {"success": False, "errors": [{"error": "Unauthorized access"}]})
                    if router.fail_sends:
                        router.fail_sends -= 1
                        return self._reply(500, {"success": False, "errors": [{"error": "Modem busy"}]})
                    data = body["data"]
                    if data["modem"] not in {m["id"] for m in router.modems}:
                        return self._reply(
                            422, {"success": False, "errors": [{"error": "Provided modem does not exist"}]}
                        )
                    router.sent.append(data)
                    return self._reply(200, {"success": True, "data": {"sms_used": 1}})
                self._not_implemented()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *args: None  # aborted TLS handshakes in the negative tests
        if tls_context:
            self.server.socket = tls_context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def router():
    r = FakeRouter()
    yield r
    r.close()


def client_for(router, scheme="http", **kwargs):
    return TeltonikaClient(f"{scheme}://127.0.0.1:{router.port}", USER, PASSWORD, **kwargs)


# -- client ---------------------------------------------------------------------------------


def test_send_logs_in_and_uses_primary_modem(router):
    client = client_for(router)
    client.send("+48600100200", "hello")
    client.send("+48600100201", "hello again")
    assert router.sent == [
        {"number": "+48600100200", "message": "hello", "modem": "2-1"},
        {"number": "+48600100201", "message": "hello again", "modem": "2-1"},
    ]
    assert router.logins == 1  # token reused
    assert router.requests.count(("GET", "/api/modems/status")) == 1  # modem looked up once


def test_older_rutos_api_layout():
    router = FakeRouter(legacy=True)
    try:
        client = client_for(router)
        client.send("+48600100200", "one")
        client.send("+48600100201", "two")
    finally:
        router.close()
    assert [(s["number"], s["modem"]) for s in router.sent] == [("+48600100200", "2-1"), ("+48600100201", "2-1")]
    assert router.logins == 1  # ubus_rpc_session used as the token
    # the newer paths are tried once, then the working ones are remembered
    assert router.requests.count(("POST", "/api/messages/actions/send")) == 1
    assert router.requests.count(("GET", "/api/modems/status")) == 1


def test_configured_modem_skips_lookup(router):
    client_for(router, modem="1-1").send("+48600100200", "hi")
    assert router.sent[0]["modem"] == "1-1"
    assert ("GET", "/api/modems/status") not in router.requests


def test_first_modem_when_none_is_primary(router):
    router.modems = [{"id": "3-1"}, {"id": "4-1"}]
    client_for(router).send("+48600100200", "hi")
    assert router.sent[0]["modem"] == "3-1"


def test_expired_token_logs_in_again(router):
    client = client_for(router)
    client.send("+48600100200", "one")
    router.expire_next_send = True
    client.send("+48600100200", "two")
    assert [s["message"] for s in router.sent] == ["one", "two"]
    assert router.logins == 2


def test_wrong_password(router):
    client = TeltonikaClient(f"http://127.0.0.1:{router.port}", USER, "wrong")
    with pytest.raises(SmsError, match="Wrong username or password"):
        client.send("+48600100200", "hi")
    assert router.sent == []


def test_router_error_message_is_reported(router):
    with pytest.raises(SmsError, match="HTTP 422 - Provided modem does not exist"):
        client_for(router, modem="9-9").send("+48600100200", "hi")


def test_unreachable_router():
    with pytest.raises(SmsError, match="unreachable"):
        TeltonikaClient("http://127.0.0.1:1", USER, PASSWORD, timeout=2).send("+48600100200", "hi")


def test_bad_url():
    with pytest.raises(ValueError):
        TeltonikaClient("ftp://router", USER, PASSWORD)


@pytest.fixture(scope="module")
def tls_cert(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("openssl not installed")
    d = tmp_path_factory.mktemp("tls")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=Teltonika"]
        + ["-keyout", str(d / "key.pem"), "-out", str(d / "cert.pem")],
        check=True,
        capture_output=True,
    )
    der = ssl.PEM_cert_to_DER_cert((d / "cert.pem").read_text())
    return d / "cert.pem", d / "key.pem", hashlib.sha256(der).hexdigest()


@pytest.fixture
def tls_router(tls_cert):
    cert, key, _ = tls_cert
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    r = FakeRouter(ctx)
    yield r
    r.close()


def test_pinned_fingerprint_accepted(tls_router, tls_cert):
    fingerprint = ":".join(tls_cert[2][i : i + 2] for i in range(0, 64, 2)).upper()  # openssl-style also works
    client_for(tls_router, "https", fingerprint=fingerprint).send("+48600100200", "hi")
    assert len(tls_router.sent) == 1


def test_wrong_fingerprint_rejected_before_login(tls_router):
    with pytest.raises(SmsError, match="fingerprint mismatch"):
        client_for(tls_router, "https", fingerprint="00" * 32).send("+48600100200", "hi")
    assert tls_router.logins == 0 and tls_router.requests == []


def test_self_signed_rejected_with_ca_verification(tls_router):
    with pytest.raises(SmsError, match="unreachable"):
        client_for(tls_router, "https", verify_tls=True).send("+48600100200", "hi")
    assert tls_router.requests == []


def test_verification_can_be_disabled(tls_router):
    client_for(tls_router, "https", verify_tls=False).send("+48600100200", "hi")
    assert len(tls_router.sent) == 1


def test_certificate_fingerprint(tls_router, tls_cert):
    assert client_for(tls_router, "https").certificate_fingerprint() == tls_cert[2]


# -- notifier -------------------------------------------------------------------------------


class FakeClient:
    def __init__(self, failures=0):
        self.sent, self.failures = [], failures
        self.done = threading.Event()

    def send(self, number, message):
        if self.failures:
            self.failures -= 1
            raise SmsError("modem busy")
        self.sent.append((number, message))
        self.done.set()


def make_notifier(client, **kwargs):
    kwargs.setdefault("text", "Alarm {time}")
    return SmsNotifier(client, ["+48600100200", "+48600100201"], **kwargs)


def wait_for(client, count):
    for _ in range(100):
        if len(client.sent) >= count:
            return
        client.done.wait(0.05)
        client.done.clear()
    raise AssertionError(f"expected {count} SMS, got {client.sent}")


def test_intrusion_sends_to_every_number():
    client = FakeClient()
    n = make_notifier(client).start()
    assert n.intrusion(when=1_000_000)
    wait_for(client, 2)
    n.stop()
    assert [number for number, _ in client.sent] == ["+48600100200", "+48600100201"]
    assert client.sent[0][1].startswith("Alarm ") and len(client.sent[0][1]) == len("Alarm 2000-01-01 00:00:00")


def test_cooldown_and_daily_limit():
    n = make_notifier(FakeClient(), cooldown=600, max_per_day=2)
    t = 1_000_000.0
    assert n.intrusion(when=t)
    assert not n.intrusion(when=t + 599)  # cooldown
    assert n.intrusion(when=t + 600)
    assert not n.intrusion(when=t + 1300)  # daily limit
    assert n.intrusion(when=t + 86400)  # next day
    assert n._jobs.qsize() == 6


def test_failed_send_is_retried(monkeypatch):
    client = FakeClient(failures=1)
    n = make_notifier(client)
    monkeypatch.setattr(n._stop, "wait", lambda delay: None)  # no real backoff
    n.start()
    n.intrusion()
    wait_for(client, 2)
    n.stop()
    assert len(client.sent) == 2


def test_send_dropped_after_retry_window(monkeypatch):
    client = FakeClient(failures=100)
    n = make_notifier(client, retry_for=20)
    monkeypatch.setattr(n._stop, "wait", lambda delay: None)
    n.intrusion()
    n.stop()  # the stop marker is queued after both jobs
    n._stop.clear()
    n._run()  # runs synchronously: retries until the window is used up, then drops
    assert client.sent == [] and client.failures < 100


def test_disabled_without_client_or_numbers():
    assert not SmsNotifier(None, ["+48600100200"], "x").intrusion()
    assert not SmsNotifier(FakeClient(), [], "x").intrusion()


def test_create_notifier_from_config():
    cfg = Config(sms_numbers=("+48600100200",), sms_router_url="https://192.168.1.1", sms_user="u", sms_password="p")
    n = create_notifier(cfg)
    assert n.enabled and n.client.host == "192.168.1.1" and n.client.scheme == "https"
    assert not create_notifier(Config(sms_numbers=("+48600100200",))).enabled


# -- helpers --------------------------------------------------------------------------------


def test_to_gsm_transliterates_polish():
    assert to_gsm("Włamanie! Żółć, gęś — źdźbło") == "Wlamanie! Zolc, ges  zdzblo"


def test_mask_number():
    assert mask_number("+48600100200") == "+48******200"


def test_numbers_and_password_not_in_repr(monkeypatch):
    monkeypatch.setenv("SMS_NUMBERS", "+48600100200")
    monkeypatch.setenv("SMS_PASSWORD", "do-not-print-me")
    text = repr(Config.from_env())
    assert "600100200" not in text and "do-not-print-me" not in text


def test_phone_numbers_parsing():
    assert _phone_numbers("+48 600 100 200, +48-600-100-201; 600100202,+48600100200") == (
        "+48600100200",
        "+48600100201",
        "600100202",
    )
    with pytest.raises(ValueError, match="abc"):
        _phone_numbers("+48600100200, abc")
