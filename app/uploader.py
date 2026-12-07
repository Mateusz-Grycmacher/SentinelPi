"""Uploads finished clips and snapshots to Google Drive through a write-only Apps Script web app.

The device only knows the web app URL and a shared secret. Each request is signed with
HMAC-SHA256 (timestamp + random nonce + file name, type and SHA-256), the secret itself is never
sent, and a captured request cannot be replayed. The script (tools/drive_upload.gs) can only
create files in one folder, so a stolen device cannot list, read or delete anything on the Drive.
The device clock must be correct (NTP): the script rejects requests older than 5 minutes.

Files wait in ``outbox/`` until the upload succeeds, so nothing is lost when Wi-Fi drops or the
container restarts; failed attempts are retried with exponential backoff.

Connection test:  python3 -m app.uploader test
"""

import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .recorder import recording_dirs

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 35 * 1024 * 1024  # Apps Script request limit is ~50 MB, base64 adds 33%
PERMANENT_ERRORS = {"bad name", "too large"}


class UploadError(Exception):
    def __init__(self, message, permanent=False):
        super().__init__(message)
        self.permanent = permanent


def sign(secret, *parts):
    """HMAC-SHA256 over the newline-joined parts; tools/drive_upload.gs computes the same."""
    return hmac.new(secret.encode(), "\n".join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


def call_script(url, body, timeout, permanent_errors=PERMANENT_ERRORS):
    """POST a JSON request to the Apps Script web app, return its JSON result or raise UploadError."""
    # Apps Script answers the POST with a 302 to script.googleusercontent.com; urllib follows
    # it with a GET, which returns the JSON result.
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UploadError(f"network: {e}") from e
    try:
        result = json.loads(raw)
    except ValueError as e:
        raise UploadError(f"unexpected response: {raw[:200]!r}") from e
    if not isinstance(result, dict):
        raise UploadError(f"unexpected response: {raw[:200]!r}")
    if not result.get("ok"):
        error = str(result.get("error", "unknown error"))
        permanent = error in permanent_errors
        if error == "stale request":
            error += " - check the device clock (NTP)"
        raise UploadError(error, permanent=permanent)
    return result


def upload_file(url, secret, path, timeout=120):
    path = Path(path)
    data = path.read_bytes()
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(f"too large ({len(data)} bytes)", permanent=True)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    digest = hashlib.sha256(data).hexdigest()
    ts = int(time.time())
    nonce = secrets.token_hex(16)
    body = {
        "name": path.name,
        "mimeType": mime,
        "sha256": digest,
        "ts": ts,
        "nonce": nonce,
        "sig": sign(secret, ts, nonce, path.name, mime, digest),
        "data": base64.b64encode(data).decode("ascii"),
    }
    return call_script(url, body, timeout)


class Uploader:
    def __init__(self, root, url, secret, timeout=120, keep_mb=1000):
        self.dirs = recording_dirs(root)
        self.url, self.secret, self.timeout = url, secret, timeout
        self.keep_bytes = int(keep_mb * 1024 * 1024)
        self.pending = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="uploader", daemon=True)

    def start(self):
        if not self.url or not self.secret:
            log.warning("UPLOAD_URL / UPLOAD_SECRET not set - clips stay in %s", self.dirs["outbox"])
            return self
        self._thread.start()
        return self

    def notify(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _outbox(self):
        return sorted(p for p in self.dirs["outbox"].iterdir() if p.is_file())

    def _run(self):
        delay = 5.0
        while not self._stop.is_set():
            files = self._outbox()
            self.pending = len(files)
            if not files:
                self._wake.wait(60)
                self._wake.clear()
                continue
            path = files[0]
            started = time.monotonic()
            try:
                result = upload_file(self.url, self.secret, path, self.timeout)
            except UploadError as e:
                if e.permanent:
                    log.error("Upload of %s rejected (%s), moved to failed/", path.name, e)
                    shutil.move(path, self.dirs["failed"] / path.name)
                    continue
                log.warning("Upload of %s failed: %s - retry in %.0f s", path.name, e, delay)
                self._stop.wait(delay)
                delay = min(delay * 2, 300.0)
                continue
            delay = 5.0
            log.info(
                "Uploaded %s (%.0f kB, %.1f s)%s",
                path.name,
                path.stat().st_size / 1024,
                time.monotonic() - started,
                " - already on Drive" if result.get("duplicate") else "",
            )
            shutil.move(path, self.dirs["uploaded"] / path.name)
            self._prune()

    def _prune(self):
        """Keep at most keep_mb of already uploaded files locally, oldest are removed first."""
        files = sorted(self.dirs["uploaded"].iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        total = 0
        for p in files:
            total += p.stat().st_size
            if total > self.keep_bytes:
                p.unlink(missing_ok=True)


def _test():
    from .config import Config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = Config.from_env()
    if not cfg.upload_url or not cfg.upload_secret:
        sys.exit("Set UPLOAD_URL and UPLOAD_SECRET (secrets/upload.env)")
    dirs = recording_dirs(cfg.record_dir)
    path = dirs["tmp"] / time.strftime("connection-test_%Y%m%d-%H%M%S.txt")
    path.write_text("SentinelPi upload test\n")
    try:
        print(upload_file(cfg.upload_url, cfg.upload_secret, path, cfg.upload_timeout))
    except UploadError as e:
        sys.exit(f"Upload failed: {e}")
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__" and sys.argv[1:] == ["test"]:
    _test()
