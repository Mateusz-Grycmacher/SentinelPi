"""MJPEG HTTP stream of annotated frames (the only preview output)."""

import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

log = logging.getLogger(__name__)

_INDEX_HTML = b"""<!doctype html><html><head><title>SentinelPi</title>
<style>body{margin:0;background:#111;display:flex;justify-content:center;align-items:center;height:100vh}
img{max-width:100%;max-height:100vh}</style></head>
<body><img src="/stream" alt="stream"></body></html>"""


class MjpegServer:
    """Serves the latest frame as multipart MJPEG at /stream."""

    def __init__(self, port, quality=80):
        self.port = port
        self.quality = quality
        self._jpeg = None
        self._seq = 0
        self._cond = threading.Condition()
        self._running = True
        self._httpd = ThreadingHTTPServer(("0.0.0.0", port), self._make_handler())
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="mjpeg", daemon=True)

    def start(self):
        self._thread.start()
        log.info("MJPEG stream: http://localhost:%d/", self.port)
        return self

    def publish(self, frame_bgr):
        ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            return
        with self._cond:
            self._jpeg = buf.tobytes()
            self._seq += 1
            self._cond.notify_all()

    def _next(self, last_seq):
        with self._cond:
            self._cond.wait_for(lambda: self._seq != last_seq or not self._running, timeout=5.0)
            return self._seq, self._jpeg

    def close(self):
        self._running = False
        with self._cond:
            self._cond.notify_all()
        self._httpd.shutdown()
        self._httpd.server_close()

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # keep container logs quiet
                log.debug("%s - " + fmt, self.address_string(), *args)

            def do_GET(self):
                if self.path == "/":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(_INDEX_HTML)))
                    self.end_headers()
                    self.wfile.write(_INDEX_HTML)
                elif self.path == "/stream":
                    self._stream()
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)

            def _stream(self):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-cache, private")
                self.end_headers()
                seq = -1
                try:
                    while server._running:
                        seq, jpeg = server._next(seq)
                        if jpeg is None:
                            continue
                        self.wfile.write(
                            b"--frame\r\nContent-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(jpeg)}\r\n\r\n".encode()
                            + jpeg
                            + b"\r\n"
                        )
                except (BrokenPipeError, ConnectionResetError):
                    pass

        return Handler
