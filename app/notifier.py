"""SMS alerts through a Teltonika router (RUTX50, RutOS 7.x) and its REST API.

    POST /api/login        {"username", "password"} -> Bearer token
    GET  modem list        used when SMS_MODEM is not set
    POST send              {"data": {"number", "message", "modem"}}

The API changed between RutOS 7.x releases; both layouts are supported, the first path that the
router implements is used and remembered:

                  newer RutOS 7.x                   older RutOS 7.x (seen on a RUTX50)
    token         data.token                        ubus_rpc_session (top level)
    modem list    /api/modems/status                /api/mobile/modems/status_basic
    send          /api/messages/actions/send        /api/mobile_utilities/sms_messages/send/actions/send

The router certificate is self-signed by default. Pin it with SMS_TLS_FINGERPRINT (SHA-256 of the
certificate, printed by ``python3 -m app.notifier fingerprint``) so the router password is sent only
to the right device. Without a fingerprint the system CAs are used (SMS_TLS_VERIFY=1), or no
verification at all (SMS_TLS_VERIFY=0, encrypted but not authenticated).

Sending runs in a background thread with retries, so a slow or offline router never blocks the
detection loop. A cooldown and a daily limit keep a flickering detector from sending dozens of SMS.

Test:  python3 -m app.notifier test           (sends a test SMS to every SMS_NUMBERS entry)
       python3 -m app.notifier fingerprint    (prints the router certificate fingerprint)
"""

import hashlib
import http.client
import json
import logging
import queue
import ssl
import sys
import threading
import time
import unicodedata
import urllib.parse

log = logging.getLogger(__name__)

# Polish letters do not decompose with NFKD (ł) or should map to plain ASCII. Without them the
# whole SMS switches to UCS-2: 70 instead of 160 characters per part.
_TRANSLIT = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def to_gsm(text):
    text = unicodedata.normalize("NFKD", text.translate(_TRANSLIT))
    return text.encode("ascii", "ignore").decode("ascii")


def mask_number(number):
    return number[:3] + "*" * max(0, len(number) - 6) + number[-3:]


# Newer layout first; see the module docstring.
MODEM_PATHS = ("/modems/status", "/mobile/modems/status_basic")
SEND_PATHS = ("/messages/actions/send", "/mobile_utilities/sms_messages/send/actions/send")
NOT_IMPLEMENTED = (404, 501)


class SmsError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class TeltonikaClient:
    def __init__(self, url, user, password, modem="", verify_tls=True, fingerprint="", timeout=15.0):
        parts = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Bad SMS_ROUTER_URL: {url!r}")
        self.scheme, self.host, self.port = parts.scheme, parts.hostname, parts.port
        self.user, self.password, self.modem = user, password, modem
        self.fingerprint = fingerprint.replace(":", "").lower()
        self.timeout = timeout
        self._token, self._token_expires = None, 0.0
        self._paths = {}  # endpoint variant -> path that this router implements
        if self.scheme == "https":
            # A pinned fingerprint replaces CA validation; it is checked before anything is sent.
            self._ssl = _unverified() if self.fingerprint or not verify_tls else ssl.create_default_context()
            if not self.fingerprint and not verify_tls:
                log.warning("SMS router certificate is not verified (set SMS_TLS_FINGERPRINT)")
        else:
            log.warning("SMS router over plain HTTP: the router password crosses the network unencrypted")

    # -- transport -------------------------------------------------------------------------
    def _connect(self):
        if self.scheme == "http":
            conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            conn.connect()
            return conn
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self._ssl)
        conn.connect()
        if self.fingerprint:
            seen = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if seen != self.fingerprint:
                conn.close()
                raise SmsError(f"router certificate fingerprint mismatch ({seen})")
        return conn

    def certificate_fingerprint(self):
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=_unverified())
        try:
            conn.connect()
            return hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        finally:
            conn.close()

    def _call(self, method, path, payload=None, auth=True):
        headers = {"Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = "Bearer " + self._login()
        try:
            conn = self._connect()
            try:
                conn.request(method, "/api" + path, body=body, headers=headers)
                resp = conn.getresponse()
                status, raw = resp.status, resp.read()
            finally:
                conn.close()
        except (OSError, http.client.HTTPException) as e:
            raise SmsError(f"router unreachable: {e}") from e
        try:
            content = json.loads(raw)
        except ValueError:
            content = {}
        if not isinstance(content, dict):
            content = {}
        if status == 401:
            self._token = None  # expired or revoked, log in again on the next call
        if status != 200 or content.get("success") is not True:
            errors = content.get("errors")
            reason = (
                errors[0].get("error") if isinstance(errors, list) and errors and isinstance(errors[0], dict) else ""
            )
            raise SmsError(f"{path}: HTTP {status}{' - ' + reason if reason else ''}", status)
        return content

    def _call_variant(self, method, paths, payload=None):
        """Call the first of ``paths`` that the router implements, remember it for the next calls."""
        known = self._paths.get(paths)
        candidates = (known,) if known else paths
        for i, path in enumerate(candidates):
            try:
                content = self._call(method, path, payload)
            except SmsError as e:
                if e.status in NOT_IMPLEMENTED and i + 1 < len(candidates):
                    continue
                raise
            self._paths[paths] = path
            return content

    # -- API -------------------------------------------------------------------------------
    def _login(self):
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        content = self._call("POST", "/login", {"username": self.user, "password": self.password}, auth=False)
        data = content.get("data") if isinstance(content.get("data"), dict) else {}
        token = data.get("token") or content.get("ubus_rpc_session")
        if not token:
            hint = " (turn off two-factor login for this user)" if data.get("2fa_login") else ""
            raise SmsError("router login returned no token" + hint)
        try:
            expires = int(data.get("expires", content.get("expires")))
        except (TypeError, ValueError):
            expires = 300
        self._token, self._token_expires = token, time.monotonic() + max(expires - 10, 10)
        return token

    def _modem(self):
        if self.modem:
            return self.modem
        data = self._call_variant("GET", MODEM_PATHS).get("data")
        modems = [m for m in (data if isinstance(data, list) else []) if isinstance(m, dict) and m.get("id")]
        if not modems:
            raise SmsError("router reports no modem, set SMS_MODEM")
        self.modem = str(next((m["id"] for m in modems if m.get("primary")), modems[0]["id"]))
        log.info("SMS modem: %s", self.modem)
        return self.modem

    def send(self, number, message):
        payload = {"data": {"number": number, "message": message, "modem": self._modem()}}
        try:
            return self._call_variant("POST", SEND_PATHS, payload)
        except SmsError as e:
            if e.status != 401:
                raise
            # The token expired between the check and the call: log in again and retry once.
            return self._call_variant("POST", SEND_PATHS, payload)


def _unverified():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class SmsNotifier:
    """Sends one SMS per number for an intrusion, in a background thread."""

    def __init__(self, client, numbers, text, cooldown=600.0, max_per_day=10, retry_for=1800.0, clock=time.time):
        self.client, self.numbers, self.text = client, tuple(numbers), text
        self.cooldown, self.max_per_day, self.retry_for = cooldown, max_per_day, retry_for
        self.clock = clock
        self._last_alert = None
        self._day, self._sent_today = None, 0
        self._jobs = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sms", daemon=True)

    @property
    def enabled(self):
        return self.client is not None and bool(self.numbers)

    def start(self):
        if self.enabled:
            self._thread.start()
            log.info("SMS alerts to %d number(s)", len(self.numbers))
        else:
            log.warning("SMS alerts disabled (SMS_NUMBERS / SMS_ROUTER_URL / SMS_USER / SMS_PASSWORD not set)")
        return self

    def stop(self):
        self._stop.set()
        self._jobs.put(None)

    def intrusion(self, when=None):
        """Queue an alert; returns False when it is skipped (disabled, cooldown or daily limit)."""
        if not self.enabled:
            return False
        now = self.clock() if when is None else when
        if self._last_alert is not None and now - self._last_alert < self.cooldown:
            log.info("SMS skipped: cooldown (%.0f s since the last alert)", now - self._last_alert)
            return False
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if day != self._day:
            self._day, self._sent_today = day, 0
        if self._sent_today >= self.max_per_day:
            log.warning("SMS skipped: daily limit of %d alerts reached", self.max_per_day)
            return False
        self._last_alert = now
        self._sent_today += 1
        message = to_gsm(self.text.format(time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))))
        for number in self.numbers:
            self._jobs.put((number, message, now))
        return True

    def _run(self):
        while not self._stop.is_set():
            job = self._jobs.get()
            if job is None:
                return
            number, message, queued = job
            delay = 5.0
            while not self._stop.is_set():
                try:
                    self.client.send(number, message)
                    log.info("SMS sent to %s", mask_number(number))
                    break
                except SmsError as e:
                    if self.clock() - queued + delay > self.retry_for:
                        log.error("SMS to %s dropped after retries: %s", mask_number(number), e)
                        break
                    log.warning("SMS to %s failed: %s - retry in %.0f s", mask_number(number), e, delay)
                    self._stop.wait(delay)
                    delay = min(delay * 2, 300.0)


def create_notifier(cfg):
    client = None
    if cfg.sms_router_url and cfg.sms_user and cfg.sms_password:
        client = TeltonikaClient(
            cfg.sms_router_url,
            cfg.sms_user,
            cfg.sms_password,
            modem=cfg.sms_modem,
            verify_tls=cfg.sms_tls_verify,
            fingerprint=cfg.sms_tls_fingerprint,
            timeout=cfg.sms_timeout,
        )
    return SmsNotifier(client, cfg.sms_numbers, cfg.sms_text, cfg.sms_cooldown, cfg.sms_max_per_day)


def _cli(command):
    from .config import Config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = Config.from_env()
    if not cfg.sms_router_url:
        sys.exit("Set SMS_ROUTER_URL (secrets/sms.env)")
    if command == "fingerprint":
        client = TeltonikaClient(cfg.sms_router_url, "", "", verify_tls=False, timeout=cfg.sms_timeout)
        print("SMS_TLS_FINGERPRINT=" + client.certificate_fingerprint())
        return
    notifier = create_notifier(cfg)
    if not notifier.enabled:
        sys.exit("Set SMS_NUMBERS, SMS_USER and SMS_PASSWORD (secrets/sms.env)")
    message = to_gsm("SentinelPi: test SMS " + time.strftime("%Y-%m-%d %H:%M:%S"))
    failed = False
    for number in notifier.numbers:
        try:
            notifier.client.send(number, message)
            print("sent to", mask_number(number))
        except SmsError as e:
            print("failed for", mask_number(number), "-", e)
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__" and sys.argv[1:2] in (["test"], ["fingerprint"]):
    _cli(sys.argv[1])
