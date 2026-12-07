"""PIN login for the web panel: session cookies and a lockout after repeated wrong PINs.

The panel is plain HTTP inside the camper's Wi-Fi, so the PIN is only as private as that network:
use WPA2/WPA3 with a strong password and a VPN (never a forwarded port) to reach it from outside.
"""

import hashlib
import hmac
import logging
import secrets
import threading
import time

log = logging.getLogger(__name__)

COOKIE = "sentinelpi_session"
MIN_PIN = 6
FREE_ATTEMPTS = 5  # wrong PINs before the lockout starts
LOCKOUT_START = 30.0  # seconds, doubled with every further wrong PIN
LOCKOUT_MAX = 300.0


class Locked(Exception):
    def __init__(self, retry_in):
        super().__init__(f"too many wrong PINs, try again in {retry_in:.0f} s")
        self.retry_in = retry_in


class Auth:
    def __init__(self, pin, session_ttl=30 * 86400, clock=time.time):
        self._digest = hashlib.sha256(pin.encode()).digest() if pin else None
        self.session_ttl = session_ttl
        self.clock = clock
        self._sessions = {}  # token -> expiry
        self._failures = 0
        self._locked_until = 0.0
        self._lock = threading.Lock()
        if pin and len(pin) < MIN_PIN:
            log.warning("PANEL_PIN is shorter than %d characters: easy to guess", MIN_PIN)

    @property
    def enabled(self):
        return self._digest is not None

    def login(self, pin, client="?"):
        """Session token for the right PIN, None for a wrong one; raises Locked during a lockout."""
        with self._lock:
            now = self.clock()
            if now < self._locked_until:
                raise Locked(self._locked_until - now)
            given = hashlib.sha256((pin or "").encode()).digest()
            if not self.enabled or not hmac.compare_digest(given, self._digest):
                self._failures += 1
                if self._failures >= FREE_ATTEMPTS:
                    wait = min(LOCKOUT_START * 2 ** (self._failures - FREE_ATTEMPTS), LOCKOUT_MAX)
                    self._locked_until = now + wait
                    log.warning(
                        "Wrong panel PIN from %s (%d in a row), locked for %.0f s", client, self._failures, wait
                    )
                else:
                    log.warning("Wrong panel PIN from %s", client)
                return None
            self._failures = 0
            self._sessions = {t: exp for t, exp in self._sessions.items() if exp > now}
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now + self.session_ttl
            log.info("Panel login from %s", client)
            return token

    def check(self, token):
        if not token:
            return False
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None:
                return False
            if expiry <= self.clock():
                del self._sessions[token]
                return False
            return True

    def logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)
