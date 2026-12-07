import http.client

import cv2
import numpy as np
import pytest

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
