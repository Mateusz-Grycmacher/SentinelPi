"""Web panel: MJPEG stream of annotated frames and, with PANEL_PIN set, arming / disarming.

Without a PIN the page is only the stream (as before) and the system cannot be disarmed. With a PIN
every path needs a login; the session cookie is HttpOnly and SameSite=Strict, and the arm / disarm
requests also need a custom header, so another web page cannot trigger them from the phone's browser.
"""

import json
import logging
import threading
import urllib.parse
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

from .auth import COOKIE, Locked

log = logging.getLogger(__name__)

_INDEX_HTML = b"""<!doctype html><html><head><title>SentinelPi</title>
<style>body{margin:0;background:#111;display:flex;justify-content:center;align-items:center;height:100vh}
img{max-width:100%;max-height:100vh}</style></head>
<body><img src="/stream" alt="stream"></body></html>"""

_LOGIN_HTML = """<!doctype html><html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SentinelPi</title>
<style>body{margin:0;background:#111;color:#eee;font:18px system-ui,sans-serif;display:flex;
justify-content:center;align-items:center;height:100vh}form{display:flex;flex-direction:column;gap:12px;
width:min(320px,90vw)}input,button{font-size:22px;padding:12px;border-radius:8px;border:1px solid #555}
button{background:#2a6;color:#fff;border:0}.err{color:#f66;min-height:1.2em}</style></head>
<body><form method="post" action="/login"><h2>SentinelPi</h2>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN"
autofocus required><button>Zaloguj</button><div class="err">{error}</div></form></body></html>"""

_PANEL_HTML = """<!doctype html><html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SentinelPi</title>
<style>body{margin:0;background:#111;color:#eee;font:18px system-ui,sans-serif;display:flex;
flex-direction:column;align-items:center;gap:12px;padding:12px}
#state{width:min(640px,95vw);padding:18px;border-radius:10px;text-align:center;font-size:26px;font-weight:600}
.DISARMED{background:#2a6}.ARMING{background:#c80}.ARMED{background:#b22}.ENTRY{background:#f00;
animation:blink 1s infinite}.OFFLINE{background:#555}@keyframes blink{50%{opacity:.4}}
.buttons{display:flex;gap:12px}button{font-size:22px;padding:14px 28px;border-radius:8px;border:0;color:#fff}
#arm{background:#b22}#disarm{background:#2a6}#logout{background:none;color:#999;font-size:16px;padding:4px}
img{max-width:100%;max-height:70vh;border-radius:6px}</style></head><body>
<div id="state" class="OFFLINE">...</div>
<div class="buttons"><button id="arm">Uzbrój</button><button id="disarm">Rozbrój</button></div>
<img src="/stream" alt="podgląd"><button id="logout">Wyloguj</button>
<script>
const box = document.getElementById("state");
function show(s) {
  let text, cls = s.mode;
  if (s.mode === "DISARMED") text = "ROZBROJONY";
  else if (s.mode === "ARMING") text = "UZBRAJANIE – wyjdź i zamknij drzwi: " + Math.ceil(s.exit_left) + " s";
  else if (s.entry_left !== null) { cls = "ENTRY"; text = "WYKRYTO OSOBĘ – rozbrój: " + Math.ceil(s.entry_left) + " s"; }
  else text = "UZBROJONY";
  box.className = cls; box.textContent = text;
}
async function call(method, path) {
  try {
    const r = await fetch(path, {method, headers: {"X-SentinelPi": "1"}});
    if (r.status === 401) { location.reload(); return; }
    if (r.ok) show(await r.json());
  } catch (e) { box.className = "OFFLINE"; box.textContent = "Brak połączenia"; }
}
document.getElementById("arm").onclick = () => call("POST", "/api/arm");
document.getElementById("disarm").onclick = () => call("POST", "/api/disarm");
document.getElementById("logout").onclick = async () => {
  await fetch("/logout", {method: "POST", headers: {"X-SentinelPi": "1"}}); location.reload();
};
call("GET", "/api/state"); setInterval(() => call("GET", "/api/state"), 1000);
</script></body></html>""".encode()

MAX_BODY = 1024


class MjpegServer:
    """Serves the latest frame as multipart MJPEG at /stream, plus the arming panel with a PIN."""

    def __init__(self, port, quality=80, arming=None, auth=None):
        self.port = port
        self.quality = quality
        self.arming = arming
        self.auth = auth if auth is not None and auth.enabled else None
        if self.auth and self.arming is None:
            raise ValueError("the panel login needs an arming controller")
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

            # -- helpers ------------------------------------------------------------------
            def _send(self, status, body, content_type, headers=()):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, data, status=HTTPStatus.OK):
                self._send(status, json.dumps(data).encode(), "application/json")

            def _redirect(self, cookie=None):
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                if cookie is not None:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()

            def _token(self):
                try:
                    morsel = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
                except CookieError:
                    return None
                return morsel.value if morsel else None

            def _logged_in(self):
                return server.auth is None or server.auth.check(self._token())

            def _login_page(self, error="", status=HTTPStatus.OK):
                self._send(status, _LOGIN_HTML.replace("{error}", error).encode(), "text/html; charset=utf-8")

            def _client(self):
                return self.client_address[0]

            # -- routes -------------------------------------------------------------------
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/":
                    if server.auth is None:
                        self._send(HTTPStatus.OK, _INDEX_HTML, "text/html; charset=utf-8")
                    elif self._logged_in():
                        self._send(HTTPStatus.OK, _PANEL_HTML, "text/html; charset=utf-8")
                    else:
                        self._login_page()
                elif path == "/stream":
                    if self._logged_in():
                        self._stream()
                    else:
                        self.send_error(HTTPStatus.UNAUTHORIZED)
                elif path == "/api/state" and server.auth is not None:
                    if self._logged_in():
                        self._json(server.arming.status())
                    else:
                        self._json({"error": "login required"}, HTTPStatus.UNAUTHORIZED)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                if server.auth is None or path not in ("/login", "/logout", "/api/arm", "/api/disarm"):
                    return self.send_error(HTTPStatus.NOT_FOUND)
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                body = self.rfile.read(length) if length else b""
                if path == "/login":
                    return self._login(body)
                # Cross-site forms cannot set this header (it would need a CORS preflight).
                if self.headers.get("X-SentinelPi") != "1":
                    return self.send_error(HTTPStatus.FORBIDDEN)
                if not self._logged_in():
                    return self._json({"error": "login required"}, HTTPStatus.UNAUTHORIZED)
                if path == "/logout":
                    server.auth.logout(self._token())
                    self._json({"ok": True})
                elif path == "/api/arm":
                    self._json(server.arming.arm(f"panel ({self._client()})"))
                else:
                    self._json(server.arming.disarm(f"panel ({self._client()})"))

            def _login(self, body):
                pin = urllib.parse.parse_qs(body.decode("utf-8", "replace")).get("pin", [""])[0]
                try:
                    token = server.auth.login(pin, self._client())
                except Locked as e:
                    return self._login_page(
                        f"Za dużo błędnych prób, spróbuj za {e.retry_in:.0f} s",
                        HTTPStatus.TOO_MANY_REQUESTS,
                    )
                if token is None:
                    return self._login_page("Zły PIN", HTTPStatus.UNAUTHORIZED)
                cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={int(server.auth.session_ttl)}"
                self._redirect(cookie)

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
