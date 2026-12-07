import http.client
import json
import urllib.parse

import cv2
import numpy as np
import pytest

from app.arming import Arming
from app.auth import Auth
from app.outputs import MjpegServer


@pytest.fixture
def server():
    srv = MjpegServer(port=0).start()
    yield srv
    srv.close()


def connect(srv):
    return http.client.HTTPConnection("127.0.0.1", srv._httpd.server_address[1], timeout=5)


def test_index_page_embeds_stream(server):
    conn = connect(server)
    conn.request("GET", "/")
    resp = conn.getresponse()
    assert resp.status == 200
    assert b'src="/stream"' in resp.read()


def test_unknown_path_is_404(server):
    conn = connect(server)
    conn.request("GET", "/secrets")
    assert conn.getresponse().status == 404


def test_stream_sends_latest_frame_as_jpeg(server):
    server.publish(np.full((40, 60, 3), 200, np.uint8))
    conn = connect(server)
    conn.request("GET", "/stream")
    resp = conn.getresponse()
    assert resp.getheader("Content-Type") == "multipart/x-mixed-replace; boundary=frame"
    assert resp.readline() == b"--frame\r\n"
    assert resp.readline() == b"Content-Type: image/jpeg\r\n"
    length = int(resp.readline().split(b":")[1])
    assert resp.readline() == b"\r\n"
    img = cv2.imdecode(np.frombuffer(resp.read(length), np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (40, 60, 3)
    assert abs(int(img.mean()) - 200) <= 2
    conn.close()


# -- panel with PIN ---------------------------------------------------------------------------
PIN = "246810"


@pytest.fixture
def panel(tmp_path):
    arming = Arming(exit_delay=60, entry_delay=30, state_file=tmp_path / "arming.json", default_armed=False)
    srv = MjpegServer(port=0, arming=arming, auth=Auth(PIN)).start()
    yield srv
    srv.close()


def request(srv, method, path, body=None, cookie=None, csrf=True):
    conn = connect(srv)
    headers = {}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-SentinelPi"] = "1"
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp, data


def login(srv, pin=PIN):
    resp, _ = request(srv, "POST", "/login", body=urllib.parse.urlencode({"pin": pin}), csrf=False)
    cookie = resp.getheader("Set-Cookie")
    return resp, cookie.split(";", 1)[0] if cookie else None


def test_panel_requires_login(panel):
    resp, data = request(panel, "GET", "/")
    assert resp.status == 200 and b'name="pin"' in data and b"/stream" not in data
    assert request(panel, "GET", "/stream")[0].status == 401
    assert request(panel, "GET", "/api/state")[0].status == 401
    assert request(panel, "POST", "/api/disarm")[0].status == 401


def test_wrong_pin(panel):
    resp, cookie = login(panel, "000000")
    assert resp.status == 401 and cookie is None


def test_login_sets_strict_http_only_cookie(panel):
    resp, cookie = login(panel)
    assert resp.status == 303 and resp.getheader("Location") == "/"
    header = resp.getheader("Set-Cookie")
    assert "HttpOnly" in header and "SameSite=Strict" in header
    resp, data = request(panel, "GET", "/", cookie=cookie)
    assert b"/api/arm" in data and b'src="/stream"' in data


def test_arm_and_disarm(panel):
    _, cookie = login(panel)
    resp, data = request(panel, "POST", "/api/arm", cookie=cookie)
    assert resp.status == 200 and json.loads(data)["mode"] == "ARMING"
    assert json.loads(request(panel, "GET", "/api/state", cookie=cookie)[1])["mode"] == "ARMING"
    resp, data = request(panel, "POST", "/api/disarm", cookie=cookie)
    assert json.loads(data)["mode"] == "DISARMED"
    assert panel.arming.mode == "DISARMED"


def test_arming_needs_csrf_header(panel):
    _, cookie = login(panel)
    assert request(panel, "POST", "/api/arm", cookie=cookie, csrf=False)[0].status == 403
    assert panel.arming.mode == "DISARMED"


def test_logout(panel):
    _, cookie = login(panel)
    assert request(panel, "POST", "/logout", cookie=cookie)[0].status == 200
    assert request(panel, "GET", "/api/state", cookie=cookie)[0].status == 401


def test_lockout_page(panel):
    for _ in range(5):
        login(panel, "1")
    resp, _ = request(panel, "POST", "/login", body="pin=" + PIN, csrf=False)
    assert resp.status == 429


def test_without_pin_there_is_no_arming_api(server):
    assert request(server, "POST", "/api/disarm")[0].status == 404
    assert request(server, "GET", "/api/state")[0].status == 404


def test_stream_works_after_login(panel):
    panel.publish(np.full((20, 30, 3), 100, np.uint8))
    _, cookie = login(panel)
    conn = connect(panel)
    conn.request("GET", "/stream", headers={"Cookie": cookie})
    resp = conn.getresponse()
    assert resp.status == 200 and resp.readline() == b"--frame\r\n"
    conn.close()


def test_garbage_cookie_is_rejected(panel):
    assert request(panel, "GET", "/api/state", cookie='sentinelpi_session="x;\\')[0].status == 401


def test_large_post_body_is_refused(panel):
    resp, _ = request(panel, "POST", "/login", body="pin=" + "1" * 2000, csrf=False)
    assert resp.status == 413


def test_login_without_arming_controller_is_an_error():
    with pytest.raises(ValueError):
        MjpegServer(port=0, auth=Auth(PIN))
